// injects/ui.js - 核心 UI 渲染及批量生成自动化控制脚本 (支持手动 JSON 导出对接与断点重载刷新)

(function() {
  "use strict";
  if (window.top !== window) return;

  console.log("[FlowUI] 界面控制器正在初始化...");

  // ----------------------------------------------------
  // 0. Trusted Types 兼容与安全 DOM 操作封装 (仅放行 createHTML，绝不放行 createScript / createScriptURL)
  // ----------------------------------------------------
  let flowTrustedPolicy = null;
  if (typeof window !== "undefined" && window.trustedTypes && window.trustedTypes.createPolicy) {
    try {
      flowTrustedPolicy = window.trustedTypes.createPolicy("flow-ui-policy", {
        createHTML: (s) => s,
      });
    } catch (e) {
      try {
        flowTrustedPolicy = window.trustedTypes.createPolicy("default", {
          createHTML: (s) => s,
        });
      } catch (err) {
        flowTrustedPolicy = window.trustedTypes.defaultPolicy || null;
      }
    }
  }

  function setSafeHTML(element, htmlContent) {
    if (!element) return;
    try {
      if (flowTrustedPolicy) {
        element.innerHTML = flowTrustedPolicy.createHTML(htmlContent);
      } else if (window.trustedTypes && window.trustedTypes.defaultPolicy) {
        element.innerHTML = window.trustedTypes.defaultPolicy.createHTML(htmlContent);
      } else {
        element.innerHTML = htmlContent;
      }
    } catch (err) {
      console.warn("[FlowUI] innerHTML 受 Trusted Types 拦截，使用 DOMParser 安全降级注入:", err);
      try {
        const doc = new DOMParser().parseFromString(htmlContent, "text/html");
        element.replaceChildren(...doc.body.childNodes);
      } catch (domErr) {
        console.warn("[FlowUI] DOMParser 降级失败，尝试 ContextualFragment:", domErr);
        try {
          const range = document.createRange();
          range.selectNodeContents(document.documentElement || document.body);
          const fragment = range.createContextualFragment(htmlContent);
          element.replaceChildren(fragment);
        } catch (rangeErr) {
          console.error("[FlowUI] 无法注入 HTML 内容:", rangeErr);
        }
      }
    }
  }

  // ----------------------------------------------------
  // 1. 消息中间件（使用 window.postMessage 桥接后台）
  // ----------------------------------------------------
  const extensionCallbacks = new Map();
  const ackedCallbacks = new Set();
  let isolatedBridgeReady = false;
  let desktopLocalImageReader = null;
  let desktopFlowDownload = null;
  let desktopFlowVideoChunk = null;
  let isDesktopWsConnected = () => false;
  let lastQuickRunTriggerAt = 0;
  const NON_RETRYABLE_ACTIONS = new Set([
    "nativeFileDrag", "nativeClick", "nativeKeyPress", "nativeHover", "download", "closeBrowser", "focusMyTab", "keepTabAwake", "fetchFlowVideoBase64"
  ]);

  function sendToExtension(action, data) {
    return new Promise((resolve) => {
      const callbackId = Math.random().toString(36).substring(2, 9) + "_" + Date.now().toString(36);
      extensionCallbacks.set(callbackId, resolve);

      const postPayload = () => {
        if (!extensionCallbacks.has(callbackId)) return;
        const targetOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
        window.postMessage({
          sender: "flow-main",
          callbackId: callbackId,
          payload: { action, ...data }
        }, targetOrigin);
      };

      // 仅在页面刚启动、content-isolated.js 尚未就绪且为只读初始化请求时才做握手机制重发；
      // 严禁对 nativeFileDrag 等有副作用的耗时操作在 800ms/2500ms 重发，否则一旦拖放耗时超过 800ms 就会触发二次/三次重复上传！
      if (!isolatedBridgeReady && !NON_RETRYABLE_ACTIONS.has(action)) {
        setTimeout(() => {
          if (!isolatedBridgeReady && !ackedCallbacks.has(callbackId)) postPayload();
        }, 800);
        setTimeout(() => {
          if (!isolatedBridgeReady && !ackedCallbacks.has(callbackId)) postPayload();
        }, 2500);
      }

      const timeoutMs = action === "fetchFlowVideoBase64" ? 90000 : (action === "nativeFileDrag" ? 45000 : (action === "readLocalImage" ? 20000 : 15000));
      setTimeout(() => {
        ackedCallbacks.delete(callbackId);
        if (extensionCallbacks.has(callbackId)) {
          extensionCallbacks.delete(callbackId);
          console.warn(`[FlowUI] sendToExtension(${action}) ${timeoutMs / 1000}秒无响应，自动跳过`);
          resolve({ error: "timeout" });
        }
      }, timeoutMs);

      postPayload();
    });
  }

  // 监听来自 content-isolated.js 的响应与广播事件
  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data) return;

    if (event.data.sender === "flow-isolated-ack") {
      isolatedBridgeReady = true;
      if (event.data.callbackId) ackedCallbacks.add(event.data.callbackId);
      return;
    }

    if (event.data.sender === "flow-isolated-open-panel") {
      isolatedBridgeReady = true;
      openPanel();
      return;
    }

    if (event.data.sender === "flow-isolated-event") {
      isolatedBridgeReady = true;
      if (["downloadCompleted", "downloadFailed"].includes(event.data.event)) {
        const taskInfo = event.data.data?.task;
        console.log("[FlowUI] 收到后台下载完成广播通知:", taskInfo);
        if (taskInfo && taskInfo.projectId === getStorageKey()) {
          const r = taskInfo.rowIndex;
          const l = taskInfo.lineIndex;
          const tBinding = state.tasks[r]?.mediaBindings?.[l];
          if (state.tasks[r]?.taskId === taskInfo.taskId && tBinding?.submissionId === taskInfo.submissionId) {
            if (event.data.event === "downloadFailed") {
              tBinding.downloadInitiated = false;
              if (taskInfo.mediaId) inFlightOrCompletedDownloads.delete(`media:${taskInfo.mediaId}`);
              if (taskInfo.submissionId) inFlightOrCompletedDownloads.delete(`sub:${taskInfo.submissionId}`);
              tBinding.downloadFailCount = (tBinding.downloadFailCount || 0) + 1;
              if (state.tasks[r].downloadIds) state.tasks[r].downloadIds[l] = null;
              if (tBinding.downloadFailCount < 3 && state.isRunning) {
                console.warn(`[FlowUI] ⚠️ 下载中断 (${event.data.data.error})，准备自动刷新签名直链重试 (${tBinding.downloadFailCount}/3)...`);
                if (tBinding.urls && taskInfo.mediaId) delete tBinding.urls[taskInfo.mediaId];
                if (Array.isArray(tBinding.mediaIds)) {
                  for (const mid of tBinding.mediaIds) {
                    if (mid) inFlightOrCompletedDownloads.delete(`media:${mid}`);
                  }
                }
                updateLineStatus(r, l, "generating", `下载受阻 (${event.data.data.error})，正在刷新视频直链自动重试 (${tBinding.downloadFailCount}/3)...`);
                saveState();
                return;
              }
              updateLineStatus(r, l, "failed", `下载失败: ${event.data.data.error}`);
              return;
            }
            tBinding.downloadInitiated = true;
            if (taskInfo.mediaId) inFlightOrCompletedDownloads.add(`media:${taskInfo.mediaId}`);
            if (taskInfo.submissionId) inFlightOrCompletedDownloads.add(`sub:${taskInfo.submissionId}`);
            if (state.tasks[r].downloadIds) state.tasks[r].downloadIds[l] = null;
            if (!Array.isArray(state.tasks[r].downloaded)) {
              state.tasks[r].downloaded = [];
            }
            state.tasks[r].downloaded[l] = true;
            updateLineStatus(r, l, "success", `自动下载成功: ${taskInfo.download_path}`);
            saveState();
          }
        }
      }
      return;
    }

    if (event.data.sender !== "flow-isolated") {
      return;
    }
    isolatedBridgeReady = true;
    const { callbackId, response } = event.data;
    ackedCallbacks.delete(callbackId);
    if (extensionCallbacks.has(callbackId)) {
      extensionCallbacks.get(callbackId)(response);
      extensionCallbacks.delete(callbackId);
    }
  });

  const downloadedUrlsSet = new Set();
  const seenVideoIdentitySet = new Set();
  function markDownloadedUrl(url) {
    if (!url || typeof url !== "string") return;
    downloadedUrlsSet.add(url);
    seenVideoIdentitySet.add(videoIdentity(url));
  }
  const discoveredVideoUrlsById = new Map();
  const inFlightOrCompletedDownloads = new Set();

  // ----------------------------------------------------
  // 2. 状态管理与配置项
  // ----------------------------------------------------
  let state = {
    tasks: [],             // 批量生成任务列表 (含 prompt, mode, image_name, local_image_path, duration, download_path, status, message, downloaded)
    taskRecord: {},        // mediaName -> 任务进度关联信息映射表
    activeTasksQueue: [],  // FIFO 活跃任务排队队列，用于与完成的视频松散匹配
    downloadedUrls: [],    // 已下载视频 URL 记录，防止重复下载
    settings: {
      interval: 5,         // 每次生成的间隔基数(秒，默认 5 秒，遵循软件规则设置)
      intervalRandom: 0,   // 随机抖动上限(秒，默认 0 秒，严格按设定间隔执行)
      useFixedWait: false, // 是否开启固定等待时间（不等前一条完成，固定间隔提交下一条）
      fixedWaitInterval: 20, // 固定等待时间(秒，默认 20 秒)
      maxLetterFor4s: 40,  // 4s视频最大字数
      maxLetterFor6s: 60,  // 6s视频最大字数
      defaultCount: 1,     // 默认生成数量
      footageType: "VIDEO_FRAMES", // 默认素材类型 (VIDEO_FRAMES 帧模式)
      resolution: "VIDEO_RESOLUTION_720P", // 默认分辨率 (720p)
      aspectRatio: "ASPECT_RATIO_9_16",    // 尺寸比例 (默认 9:16 竖屏)
      videoModel: "omni_1_2_flash"       // 生成模型 (默认 Omni 1.2 Flash)
    },
    presets: [             // 提示词模板预设 (首尾拼接)
      { name: "无模版(直接填入)", content: "\n\n" },
      { name: "写实风格电影感", content: "A cinematic film of\n\n4k resolution, highly detailed, photorealistic." },
      { name: "3D卡通动画", content: "A 3D animated scene of\n\npixar style, vibrant colors, clay model." },
      { name: "极简插画", content: "A minimalist vector illustration of\n\nflat color, clean lines, modern design." }
    ],
    isRunning: false,
    isSuspended: false,
    activeProjectId: "",
    currentIndex: 0,       // 当前正在跑的任务索引
    currentLineIndex: 0,   // 当前正在跑的提示词分行索引
    retryCount: 0          // 单个任务失败刷新重试计数
  };

  // 检测当前是否为 Google Vids 页面
  function isVidsPage() {
    return location.hostname === "docs.google.com" && (location.pathname === "/videos" || location.pathname.includes("/videos/"));
  }

  // 生成缓存 KEY 规则：工程ID + 合集ID (或 Vids 文档 ID)
  function getStorageKey() {
    const url = location.href;
    if (isVidsPage()) {
      const vidsMatch = url.match(/\/videos\/d\/([^/]+)/);
      return vidsMatch ? `vids_${vidsMatch[1]}` : "default-vids-project";
    }
    const projectMatch = url.match(/\/project\/([^/]+)/);
    const collectionMatch = url.match(/\/collection\/([^/]+)/);
    const pId = projectMatch ? projectMatch[1] : "";
    const cId = collectionMatch ? collectionMatch[1] : "";
    return [pId, cId].filter(Boolean).join("-") || "default-flow-project";
  }

  // 写入配置和状态到 Storage (通过插件 Background 存储)
  async function saveState() {
    const key = getStorageKey();
    state.activeProjectId = key;
    
    const dataToSave = {
      [`tasks_${key}`]: state.tasks,
      settings: state.settings,
      presets: state.presets,
      [`taskRecord_${key}`]: state.taskRecord,
      [`downloadedUrls_${key}`]: Array.from(downloadedUrlsSet),
      [`isRunning_${key}`]: state.isRunning,
      [`currentIndex_${key}`]: state.currentIndex,
      [`currentLineIndex_${key}`]: state.currentLineIndex,
      [`retryCount_${key}`]: state.retryCount
    };
    
    const res = await sendToExtension("setStorage", { data: dataToSave });
    if (res && res.error) {
      console.error("[FlowUI] 保存状态失败:", res.error);
      if (res.error.includes("失效") || res.error.includes("invalidated")) {
        showToast("检测到插件连接失效，请刷新网页以重新连接！", 8000);
      }
    }
  }

  // 从 Storage 读取配置和状态
  async function loadState() {
    const key = getStorageKey();
    state.activeProjectId = key;
    
    const saved = await sendToExtension("getStorage", {
      keys: [
        `tasks_${key}`, "settings", "presets", `taskRecord_${key}`, `downloadedUrls_${key}`,
        `isRunning_${key}`, `currentIndex_${key}`, `currentLineIndex_${key}`, `retryCount_${key}`
      ]
    });
    
    if (saved) {
      if (saved.error) {
        console.error("[FlowUI] 加载状态失败:", saved.error);
        if (saved.error.includes("失效") || saved.error.includes("invalidated")) {
          showToast("检测到插件连接失效或重启，请刷新网页以重新连接！", 8000);
        }
        return;
      }
      // 关键保护：当批量队列正在内存中运行时，严禁用 Storage 快照覆盖内存中的 state.tasks 引用，否则会导致 runBatch 持有旧对象引用而丢失下载完成状态！
      const isLiveRunning = state.isRunning && Array.isArray(state.tasks) && state.tasks.length > 0;
      if (!isLiveRunning && saved[`tasks_${key}`]) state.tasks = saved[`tasks_${key}`];
      if (saved.settings) state.settings = { ...state.settings, ...saved.settings };
      // 迁移: 旧默认值 VIDEO_REFERENCES / veo_fast / 已下线的 omni_1_1_flash / 别名 veo-3.1-lite-no-watermark-public 统一规范化
      if (state.settings.videoModel === "VIDEO_REFERENCES" || state.settings.videoModel === "omni_1_1_flash" || !state.settings.videoModel) {
        state.settings.videoModel = "omni_1_2_flash";
      } else if (
        state.settings.videoModel === "veo-3.1-lite-no-watermark-public" ||
        state.settings.videoModel === "veo_3_1_lite_no_watermark_public"
      ) {
        state.settings.videoModel = "veo_3_1_lite_low_priority";
      } else if (state.settings.videoModel === "veo_3_1_lite_ultra") {
        state.settings.videoModel = "veo_3_1_lite_ultra";
      } else if (state.settings.videoModel === "veo_fast") {
        state.settings.videoModel = "veo_3_1_fast";
      }
      if (saved.presets) state.presets = saved.presets;
      if (!isLiveRunning && saved[`taskRecord_${key}`]) state.taskRecord = saved[`taskRecord_${key}`];
      if (saved[`downloadedUrls_${key}`] && Array.isArray(saved[`downloadedUrls_${key}`])) {
        state.downloadedUrls = saved[`downloadedUrls_${key}`];
        saved[`downloadedUrls_${key}`].forEach(u => markDownloadedUrl(u));
      }
      if (!isLiveRunning) {
        // 重新打开浏览器或刷新界面（含 Flow 与 Vids）时，严禁自动恢复运行未完成的任务
        state.isRunning = false;
        state.isSuspended = false;
        if (Array.isArray(state.tasks)) {
          state.tasks.forEach(t => {
            if (!t) return;
            // 统一关闭按换行符拆分多任务的历史状态：每个任务始终对应 1 条完整提示词
            t.single_prompt = true;
            if (Array.isArray(t.status)) {
              const firstStatus = t.status[0] === "running" ? "pending" : (t.status[0] || "pending");
              t.status = [firstStatus];
            } else if (t.status === "running") {
              t.status = ["pending"];
            }
            if (Array.isArray(t.message) && t.message.length > 1) {
              t.message = [t.message[0] || ""];
            }
            if (Array.isArray(t.downloaded) && t.downloaded.length > 1) {
              t.downloaded = [Boolean(t.downloaded[0])];
            }
          });
        }
        if (saved[`isRunning_${key}`]) {
          sendToExtension("setStorage", {
            data: {
              [`isRunning_${key}`]: false,
              [`tasks_${key}`]: state.tasks
            }
          });
        }
        if (saved[`currentIndex_${key}`] !== undefined) state.currentIndex = saved[`currentIndex_${key}`];
        state.currentLineIndex = 0;
        if (saved[`retryCount_${key}`] !== undefined) state.retryCount = saved[`retryCount_${key}`];
      }
    }
  }

  // ----------------------------------------------------
  // 3. UI 界面构建
  // ----------------------------------------------------
  let fabEl = null;
  let overlayEl = null;
  let importDialogEl = null;

  function createUI() {
    const targetParent = document.body || document.documentElement;
    let existingFab = document.getElementById("flow-batch-fab");
    if (existingFab && (!existingFab.querySelector("#flow-batch-fab-quick") || !existingFab.querySelector("#flow-batch-fab-vids"))) {
      // 旧版单/双按钮（或独立世界兜底按钮）→ 替换为三按钮胶囊框 (⚡ + 🎬 Vids + ➕)
      existingFab.remove();
      existingFab = null;
    }
    const existingOverlay = document.getElementById("flow-batch-overlay");
    const existingImport = document.getElementById("flow-import-dialog");
    const existingAlarm = document.getElementById("flow-alarm-dialog");
    if (existingAlarm) existingAlarm.remove();
    const existingToast = document.getElementById("flow-batch-toast");
    if (existingFab && existingOverlay && targetParent && targetParent.contains(existingFab)) {
      if (document.body) {
        if (existingOverlay.parentNode !== document.body) document.body.appendChild(existingOverlay);
        if (existingImport && existingImport.parentNode !== document.body) document.body.appendChild(existingImport);
        if (existingToast && existingToast.parentNode !== document.body) document.body.appendChild(existingToast);
      }
      return;
    }

    console.log("[FlowUI] 正在创建控制台 UI 界面...", location.href);

    if (!existingFab) {
      // 三按钮悬浮胶囊框：上 ⚡ 一键导入剪贴板并开始；中 🎬 Google Vids 逐个生成模式；下 + 打开控制面板
      // 在 Vids 页面上，右侧是 AI 视频片段侧边栏，因此自动将悬浮胶囊框置于页面左侧，绝不遮挡右侧生成栏！
      const horizontalPos = isVidsPage() ? "left: 24px !important;" : "right: 24px !important;";
      fabEl = document.createElement("div");
      fabEl.id = "flow-batch-fab";
      fabEl.style.cssText = `position: fixed !important; bottom: 120px !important; ${horizontalPos} width: 56px !important; height: 168px !important; border-radius: 28px !important; background: linear-gradient(180deg, #8b5cf6, #3b82f6) !important; box-shadow: 0 8px 32px rgba(139, 92, 246, 0.6), inset 0 2px 4px rgba(255, 255, 255, 0.3) !important; display: flex !important; flex-direction: column !important; align-items: stretch !important; justify-content: stretch !important; cursor: default !important; z-index: 2147483647 !important; border: 2px solid rgba(255, 255, 255, 0.2) !important; box-sizing: border-box !important; overflow: hidden !important; padding: 0 !important; transform: none !important;`;

      const makeFabBtn = (title, pathD, color, viewBox) => {
        const btn = document.createElement("div");
        btn.title = title;
        btn.style.cssText = "flex: 1 1 33.33% !important; display: flex !important; align-items: center !important; justify-content: center !important; cursor: pointer !important; transition: background 0.15s ease !important; background: transparent !important;";
        btn.addEventListener("mouseenter", () => btn.style.setProperty("background", "rgba(255,255,255,0.18)", "important"));
        btn.addEventListener("mouseleave", () => btn.style.setProperty("background", "transparent", "important"));
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("viewBox", viewBox || "0 0 24 24");
        svg.setAttribute("width", "24");
        svg.setAttribute("height", "24");
        svg.style.cssText = `width: 24px !important; height: 24px !important; fill: ${color} !important; pointer-events: none !important; transform: none !important;`;
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("d", pathD);
        path.setAttribute("fill", color);
        svg.appendChild(path);
        btn.appendChild(svg);
        return btn;
      };

      const makeDivider = () => {
        const div = document.createElement("div");
        div.style.cssText = "height: 1px !important; margin: 0 10px !important; background: rgba(255,255,255,0.35) !important; flex: 0 0 1px !important;";
        return div;
      };

      const quickBtn = makeFabBtn("⚡ 一键执行：读取剪贴板 JSON → 导入 → 开始批量生成",
        "M13 2L4.5 13.5H11L10 22L19.5 10.5H13L13 2Z", "#FDE047");
      quickBtn.id = "flow-batch-fab-quick";
      quickBtn.addEventListener("click", (e) => { e.stopPropagation(); quickRunFromClipboard(); });

      const vidsBtn = makeFabBtn("🎬 Vids 专属一键生成：自动打开 AI 视频侧边栏 → 切换「添加动画」→ 逐个任务上传图片、生成并下载视频 (无 50 积分限制)",
        "M18 4l2 4h-3l-2-4h-2l2 4h-3l-2-4H8l2 4H7L5 4H4c-1.1 0-1.99.9-1.99 2L2 18c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V4h-4zm-6.75 11.25L10 18l-1.25-2.75L6 14l2.75-1.25L10 10l1.25 2.75L14 14l-2.75 1.25zm5.69-3.31L16 14l-.94-2.06L13 11l2.06-.94L16 8l.94 2.06L19 11l-2.06.94z", "#67E8F9");
      vidsBtn.id = "flow-batch-fab-vids";
      vidsBtn.addEventListener("click", (e) => { e.stopPropagation(); vidsQuickRunFromClipboard(); });

      const openBtn = makeFabBtn("打开批量生成助手控制面板", "M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z", "#ffffff");
      openBtn.id = "flow-batch-fab-open";
      openBtn.addEventListener("click", (e) => { e.stopPropagation(); openPanel(); });

      fabEl.appendChild(quickBtn);
      fabEl.appendChild(makeDivider());
      fabEl.appendChild(vidsBtn);
      fabEl.appendChild(makeDivider());
      fabEl.appendChild(openBtn);

      if (targetParent) {
        targetParent.appendChild(fabEl);
        console.log("[FlowUI] FAB 三按钮已挂载至:", targetParent.tagName);
      }
    } else {
      fabEl = existingFab;
      if (targetParent && !targetParent.contains(fabEl)) {
        targetParent.appendChild(fabEl);
      }
    }

    if (document.getElementById("flow-batch-overlay")) {
      if (document.body) {
        for (const id of ["flow-batch-overlay", "flow-import-dialog", "flow-batch-toast"]) {
          const node = document.getElementById(id);
          if (node && node.parentNode !== document.body) document.body.appendChild(node);
        }
      }
      return;
    }

    // 创建控制面板遮罩层 (使用 setSafeHTML 安全注入)
    overlayEl = document.createElement("div");
    overlayEl.id = "flow-batch-overlay";
    const panelTitleText = isVidsPage()
      ? "FlowCue · Google Vids 逐个生成与自动下载助手 (无 50 积分限制)"
      : "Flow 批量生成与自动下载助手";
    setSafeHTML(overlayEl, `
      <div id="flow-batch-panel">
        <div id="flow-batch-panel-header">
          <h2>
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color: #a78bfa;"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"></path><polyline points="3.27 6.96 12 12.01 20.73 6.96"></polyline><line x1="12" y1="22.08" x2="12" y2="12"></line></svg>
            ${panelTitleText}
            <span id="flow-ext-version-badge" style="font-size: 12px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: rgba(139, 92, 246, 0.22); color: #c4b5fd; border: 1px solid rgba(139, 92, 246, 0.4); margin-left: 8px; vertical-align: middle; display: none;"></span>
          </h2>
          <div style="display:flex; align-items:center; gap:8px; flex-shrink:0;">
            <button class="flow-btn secondary" id="btn-toggle-drawer" style="padding:4px 10px; font-size:11px;" title="展开或折叠右侧自动化参数设置栏">⚙️ 设置栏</button>
            <div class="flow-close-btn" id="flow-panel-close">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>
            </div>
          </div>
        </div>
        
        <div id="flow-batch-panel-content">
          <!-- 左侧：任务表格 -->
          <div id="flow-table-container">
            <table class="flow-table" id="flow-tasks-table">
              <thead>
                <tr>
                  <th style="width: 10%; text-align: center;">序号/项目</th>
                  <th style="width: 8%; text-align: center;">图片</th>
                  <th style="width: 21%;">提示词文本</th>
                  <th style="width: 9%;">模板</th>
                  <th style="width: 8%;">素材类型</th>
                  <th style="width: 7%;">时长/清晰</th>
                  <th style="width: 5%; text-align: center;">数量</th>
                  <th style="width: 21%;">状态与进度</th>
                  <th style="width: 11%; text-align: center;">操作</th>
                </tr>
              </thead>
              <tbody>
                <!-- 动态渲染 -->
              </tbody>
            </table>
          </div>

          <!-- 右侧：设置面板 -->
          <div id="flow-settings-drawer">
            <h3 style="margin-top: 0; margin-bottom: 4px; font-family: var(--flow-font-heading); font-size: 13px; border-bottom: 1px solid var(--flow-border-glass); padding-bottom: 6px;">自动化参数配置</h3>
            
            <div class="settings-group">
              <label>生成间隔基数 (秒)</label>
              <input type="number" class="settings-input" id="cfg-interval" min="0" value="5">
            </div>

            <div class="settings-group" style="background: rgba(56,189,248,0.08); border: 1px solid rgba(56,189,248,0.28); border-radius: 6px; padding: 6px 8px;">
              <label style="display:flex; align-items:center; gap:5px; cursor:pointer; color:#38bdf8; font-weight:600;">
                <input type="checkbox" id="cfg-use-fixed-wait" style="margin:0; cursor:pointer;">
                <span>⏩ 固定等待时间</span>
              </label>
              <input type="number" class="settings-input" id="cfg-fixed-wait" min="1" max="600" value="20" title="开启后不等上一条完成，每间隔该秒数自动提交下一条（全部提交后再等待下载收尾）">
            </div>
            
            <div class="settings-group">
              <label>随机抖动时间 (秒)</label>
              <input type="number" class="settings-input" id="cfg-random" min="0" value="0">
            </div>
            
            <div class="settings-group">
              <label>4秒视频最大字数限额</label>
              <input type="number" class="settings-input" id="cfg-max4s" min="1" value="40">
            </div>
            
            <div class="settings-group">
              <label>6秒视频最大字数限额</label>
              <input type="number" class="settings-input" id="cfg-max6s" min="1" value="60">
            </div>

            <div class="settings-group">
              <label>画面尺寸 / 比例</label>
              <select class="settings-input" id="cfg-aspect" style="background: rgba(255,255,255,0.05); color: var(--flow-text-primary);">
                <option value="ASPECT_RATIO_9_16" selected>9:16 (竖屏 / 手机短视频 默认)</option>
                <option value="ASPECT_RATIO_16_9">16:9 (横屏 / 宽屏)</option>
                <option value="ASPECT_RATIO_1_1">1:1 (正方形)</option>
              </select>
            </div>

            <div class="settings-group">
              <label>视频生成模型</label>
              <select class="settings-input" id="cfg-model" style="background: rgba(255,255,255,0.05); color: var(--flow-text-primary);">
                <option value="omni_1_2_flash" selected>Omni 1.2 Flash (默认)</option>
                <option value="veo_3_1_lite">Veo 3.1 - Lite (普通号 · 固定8秒 · 10积分)</option>
                <option value="veo_3_1_lite_ultra">Veo 3.1 - Lite (Ultra号 · 4/6/8秒 · 5积分)</option>
                <option value="veo_3_1_lite_low_priority">Veo 3.1 - Lite [Lower Priority] (Ultra免费 · 0积分)</option>
              </select>
            </div>

            <div class="settings-group">
              <label>清晰度 / 分辨率</label>
              <select class="settings-input" id="cfg-resolution" style="background: rgba(255,255,255,0.05); color: var(--flow-text-primary);">
                <option value="VIDEO_RESOLUTION_720P" selected>720p (高清 默认)</option>
                <option value="VIDEO_RESOLUTION_360P">360p (低分辨率 / 省流量)</option>
                <option value="VIDEO_RESOLUTION_1080P">1080p (全高清)</option>
              </select>
            </div>

            <div class="settings-group">
              <label>默认素材模式</label>
              <select class="settings-input" id="cfg-footagetype" style="background: rgba(255,255,255,0.05); color: var(--flow-text-primary);">
                <option value="VIDEO_FRAMES" selected>帧模式 (首帧作为起始视频帧 默认)</option>
                <option value="VIDEO_REFERENCES">素材模式 (图片作为参考物)</option>
              </select>
            </div>

            <div class="settings-group" style="margin-top: 20px; border-top: 1px solid var(--flow-border-glass); padding-top: 15px;">
              <label style="font-weight: 600;">模版自定义预设</label>
              <button class="flow-btn secondary" id="btn-add-preset" style="font-size: 12px; padding: 6px 12px;">新建模板</button>
              <div id="presets-list-container" style="display:flex; flex-direction:column; gap:8px; margin-top:8px; max-height: 180px; overflow-y:auto;">
                <!-- 预设列表 -->
              </div>
            </div>
          </div>
        </div>

        <div id="flow-batch-panel-footer">
          <div class="footer-actions-left">
            <button class="flow-btn secondary" id="btn-load-images">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>
              加载页面图片
            </button>
            <button class="flow-btn secondary" id="btn-open-import" style="border-color: #8b5cf6; color: #a78bfa;">
              导入外部 JSON
            </button>
            <button class="flow-btn secondary" id="btn-upload-local" style="border-color: #10b981; color: #34d399;" title="把任务中的本地图片（local_image_path）真实上传到当前 Flow 项目">
              上传本地图片到 Flow
            </button>
            <button class="flow-btn secondary" id="btn-copy-report">
              导出结果报告
            </button>
            <button class="flow-btn secondary" id="btn-clear-tasks" style="color: #ef4444; border-color: rgba(239,68,68,0.2);" title="清空表格中的全部任务">
              清空全部任务列表
            </button>
          </div>
          <div class="footer-actions-right">
            <button class="flow-btn danger" id="btn-stop-batch" style="display: none !important;">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="2"></rect></svg>
              停止生成
            </button>
            <button class="flow-btn primary" id="btn-start-batch">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
              开始批量生成
            </button>
          </div>
        </div>
      </div>
    `);
    targetParent.appendChild(overlayEl);

    // 创建粘贴导入弹窗
    importDialogEl = document.createElement("div");
    importDialogEl.id = "flow-import-dialog";
    setSafeHTML(importDialogEl, `
      <div class="import-box">
        <h3 class="import-title">
          导入外部数据配置 (多套 JSON)
          <span style="font-size:11px; font-weight:normal; color:var(--flow-text-secondary);">支持多任务数组一键导入</span>
        </h3>
        <textarea class="import-textarea" id="flow-import-textarea" placeholder='请在此处粘贴 Python 导出的 JSON 数组配置...\n例如:\n[\n  {\n    "prompt": "Un perro corriendo",\n    "mode": "VIDEO_FRAMES",\n    "image_name": "dog.png",\n    "duration": 6,\n    "download_path": "D:\\\\videos\\\\project\\\\dog.mp4"\n  }\n]'></textarea>
        <div class="import-actions">
          <button class="flow-btn secondary" id="btn-import-cancel">取消</button>
          <button class="flow-btn primary" id="btn-import-confirm">确认导入</button>
        </div>
      </div>
    `);
    targetParent.appendChild(importDialogEl);

    // 创建 Toast 元素
    const toast = document.createElement("div");
    toast.id = "flow-batch-toast";
    toast.className = "flow-toast";
    targetParent.appendChild(toast);

    // 安全绑定基础 UI 事件
    const safeOn = (id, event, handler) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener(event, handler);
      else console.warn(`[FlowUI] 挂载未找到元素 #${id}`);
    };

    safeOn("flow-panel-close", "click", () => closePanel());
    if (overlayEl) {
      overlayEl.addEventListener("click", (e) => {
        if (e.target === overlayEl) closePanel();
      });
    }

    // 绑定数据导入/导出/加载按钮
    safeOn("btn-load-images", "click", () => loadPageImages());
    safeOn("btn-open-import", "click", () => openImportDialog());
    safeOn("btn-import-cancel", "click", () => closeImportDialog());
    safeOn("btn-import-confirm", "click", () => handleJSONImport());
    safeOn("btn-copy-report", "click", () => copyExecutionReport());
    safeOn("btn-upload-local", "click", () => {
      if (batchPromise) { showToast("请先停止队列，再手动上传图片"); return; }
      uploadLocalImagesToFlow({ respectRegistry: false });
    });
    
    safeOn("btn-clear-tasks", "click", () => {
      if (batchPromise) { showToast("请先停止队列，再清空任务列表"); return; }
      if (confirm("确定清空插件中的全部任务列表吗？Flow 云端项目和已下载文件不受影响。")) {
        state.tasks = [];
        state.taskRecord = {};
        state.activeTasksQueue = [];
        state.currentIndex = 0;
        state.currentLineIndex = 0;
        state.retryCount = 0;
        renderTable();
        saveState();
        showToast("已清空全部任务列表");
      }
    });

    overlayEl.addEventListener("click", event => {
      if (!batchPromise) return;
      const target = event.target.closest("button, input, select, textarea");
      if (!target) return;
      if (target.closest("#flow-tasks-table") || ["btn-open-import", "btn-load-images", "btn-clear-tasks"].includes(target.id)) {
        event.preventDefault();
        event.stopImmediatePropagation();
        showToast("请先停止队列，再修改任务");
      }
    }, true);
    safeOn("btn-start-batch", "click", () => startBatch());
    safeOn("btn-stop-batch", "click", () => stopBatch());

    bindSettingsEvents();
  }

  function showToast(message, duration = 3000) {
    let el = document.getElementById("flow-batch-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "flow-batch-toast";
      el.className = "flow-toast";
      (document.body || document.documentElement).appendChild(el);
    } else if (document.body && el.parentNode !== document.body) {
      document.body.appendChild(el);
    }
    el.innerText = message;
    el.style.cssText = "position: fixed !important; bottom: 24px !important; left: 24px !important; background: rgba(18, 18, 22, 0.95) !important; backdrop-filter: blur(8px) !important; border: 1px solid rgba(255, 255, 255, 0.15) !important; padding: 12px 24px !important; border-radius: 12px !important; color: #f3f4f6 !important; box-shadow: 0 8px 32px rgba(0,0,0,0.5) !important; font-size: 14px !important; z-index: 2147483647 !important; transform: translateY(0) !important; opacity: 1 !important; pointer-events: none !important; display: block !important;";
    el.classList.add("show");
    setTimeout(() => {
      el.classList.remove("show");
      el.style.setProperty("display", "none", "important");
    }, duration);
  }

  async function openPanel() {
    console.log("[FlowUI] 正在呼出主控制面板...");
    if (!overlayEl) overlayEl = document.getElementById("flow-batch-overlay");
    if (!overlayEl) {
      console.warn("[FlowUI] 遮罩层丢失，正在重新创建 UI...");
      createUI();
      overlayEl = document.getElementById("flow-batch-overlay");
    }

    if (overlayEl) {
      overlayEl.style.cssText = "position: fixed !important; top: 0 !important; left: 0 !important; width: 100vw !important; height: 100vh !important; background: rgba(0, 0, 0, 0.75) !important; backdrop-filter: blur(12px) !important; z-index: 2147483640 !important; display: flex !important; align-items: center !important; justify-content: center !important; opacity: 1 !important; pointer-events: auto !important;";
      overlayEl.classList.add("active");
    }

    const panel = document.getElementById("flow-batch-panel");
    if (panel) {
      panel.style.cssText = "width: 92vw !important; height: 88vh !important; max-width: 1400px !important; background: #121216 !important; border: 1px solid rgba(255, 255, 255, 0.15) !important; border-radius: 20px !important; box-shadow: 0 24px 64px rgba(0, 0, 0, 0.8) !important; display: flex !important; flex-direction: column !important; color: #f3f4f6 !important; overflow: hidden !important; z-index: 2147483641 !important; pointer-events: auto !important;";
    }

    try {
      if (!state.isRunning || !Array.isArray(state.tasks) || state.tasks.length === 0) {
        await loadState();
      }
    } catch (e) {
      console.warn("[FlowUI] 读取状态异常:", e);
    }
    
    // 安全同步设置项输入框
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el && val !== undefined) el.value = val;
    };
    setVal("cfg-interval", state.settings.interval);
    setVal("cfg-random", state.settings.intervalRandom);
    const fwChk = document.getElementById("cfg-use-fixed-wait");
    const fwInp = document.getElementById("cfg-fixed-wait");
    if (fwChk) fwChk.checked = !!state.settings.useFixedWait;
    if (fwInp) {
      fwInp.value = Math.max(1, Math.min(600, Number(state.settings.fixedWaitInterval) || 20));
      fwInp.disabled = !state.settings.useFixedWait;
    }
    setVal("cfg-max4s", state.settings.maxLetterFor4s);
    setVal("cfg-max6s", state.settings.maxLetterFor6s);
    setVal("cfg-aspect", state.settings.aspectRatio || "ASPECT_RATIO_9_16");
    setVal("cfg-model", state.settings.videoModel || "omni_1_2_flash");
    setVal("cfg-resolution", state.settings.resolution || "VIDEO_RESOLUTION_720P");
    setVal("cfg-footagetype", state.settings.footageType || "VIDEO_FRAMES");
    
    try {
      renderTable();
    } catch (e) {
      console.warn("[FlowUI] 渲染任务表异常:", e);
    }
    try {
      renderPresetsList();
    } catch (e) {
      console.warn("[FlowUI] 渲染模板列表异常:", e);
    }
  }

  function closePanel() {
    if (!overlayEl) overlayEl = document.getElementById("flow-batch-overlay");
    if (overlayEl) {
      overlayEl.style.cssText = "display: none !important; opacity: 0 !important; pointer-events: none !important;";
      overlayEl.classList.remove("active");
    }
  }

  // ⚡ 一键执行：剪贴板 JSON → 打开面板 → 导入外部 JSON → 粘贴 → 确认导入 → 开始批量生成
  let quickRunBusy = false;
  async function quickRunFromClipboard() {
    if (quickRunBusy) return;
    if (batchPromise) { showToast("⚡ 批量生成正在运行中，请先停止后再使用一键执行", 4000); return; }
    quickRunBusy = true;
    try {
      // 3. 先读取剪贴板（必须在点击后立即读取，否则浏览器会拒绝）
      let text = "";
      try {
        text = ((await navigator.clipboard.readText()) || "").trim();
      } catch (e) {
        console.warn("[FlowUI] 读取剪贴板失败:", e);
        showToast("⚡ 无法读取剪贴板：请在地址栏左侧允许本网站「剪贴板」权限后重试", 6000);
        return;
      }
      if (!text) { showToast("⚡ 剪贴板为空，请先在软件中点击「复制任务 JSON」", 5000); return; }
      if (!text.startsWith("[")) { showToast("⚡ 剪贴板内容不是任务 JSON（应以 [ 开头），已取消", 5000); return; }

      // 1. 打开 UI 控制页面
      await openPanel();
      await delay(500);

      // 1.5. 在导入前先彻底清空原本的任务列表与执行游标（防止残留 currentIndex 跳过新任务）
      state.tasks = [];
      state.taskRecord = {};
      state.activeTasksQueue = [];
      state.currentIndex = 0;
      state.currentLineIndex = 0;
      state.retryCount = 0;
      state.globalProcessedTasks = 0;
      lastQuickRunTriggerAt = Date.now();
      renderTable();
      await saveState();
      await delay(100);

      // 2. 点击「导入外部 JSON」
      const btnOpenImport = document.getElementById("btn-open-import");
      if (!btnOpenImport) { showToast("⚡ 未找到「导入外部 JSON」按钮"); return; }
      btnOpenImport.click();
      await delay(350);

      // 4. 粘贴到「导入外部数据配置 (多套 JSON)」
      const ta = document.getElementById("flow-import-textarea");
      if (!ta) { showToast("⚡ 未找到导入输入框"); return; }
      ta.value = text;
      ta.dispatchEvent(new Event("input", { bubbles: true }));
      await delay(250);

      // 5. 点击「确认导入」
      const before = state.tasks.length;
      const btnConfirm = document.getElementById("btn-import-confirm");
      if (!btnConfirm) { showToast("⚡ 未找到「确认导入」按钮"); return; }
      btnConfirm.click();
      await delay(500);
      await saveState();
      const added = state.tasks.length - before;
      if (added <= 0) { showToast("⚡ 导入未成功，已停止，未开始生成", 5000); return; }

      // 6. 点击「开始批量生成」（预检待上传图片数，避免提示语覆盖上传进度或错误提示）
      const pendingUploadsBeforeStart = isVidsPage()
        ? []
        : getTasksNeedingUpload(null, { respectRegistry: true, requireRegistryForLocalPath: false });
      await delay(300);
      const btnStart = document.getElementById("btn-start-batch");
      if (!btnStart) { showToast("⚡ 未找到「开始批量生成」按钮"); return; }
      lastQuickRunTriggerAt = Date.now();
      btnStart.click();
      if (isVidsPage()) {
        await delay(400);
        closePanel();
        showToast(`🎬 [Vids 模式] 已导入 ${added} 个任务，开始逐个上传图片并生成视频！`, 5000);
      } else if (pendingUploadsBeforeStart.length > 0) {
        showToast(`⚡ 已导入 ${added} 个任务，正在先上传 ${pendingUploadsBeforeStart.length} 张本地图片到 Flow...`, 4000);
      } else {
        showToast(`⚡ 已导入 ${added} 个任务（所需图片已在当前项目中），开始批量生成`, 4000);
      }
    } catch (e) {
      console.error("[FlowUI] 一键执行异常:", e);
      showToast(`⚡ 一键执行出错：${e.message}`, 6000);
    } finally {
      quickRunBusy = false;
    }
  }

  // 🎬 Google Vids 专属一键生成：自动打开右侧 AI 视频片段侧边栏 → 切换「添加动画」→ 读取剪贴板 JSON（或已有任务）逐个上传图片、生成并下载
  async function vidsQuickRunFromClipboard() {
    if (quickRunBusy) return;
    if (batchPromise) {
      await openPanel();
      showToast("🎬 Vids 队列正在运行中，您可在控制面板查看进度或点击「停止生成」", 4000);
      return;
    }
    if (!isVidsPage()) {
      showToast("🎬 正在为您打开 Google Vids 页面，进入视频项目后再次点击 🎬 按钮即可开始！", 6000);
      window.open("https://docs.google.com/videos/", "_blank");
      return;
    }
    quickRunBusy = true;
    try {
      let text = "";
      try {
        text = ((await navigator.clipboard.readText()) || "").trim();
      } catch (e) {
        console.warn("[FlowUI] [Vids] 读取剪贴板提示:", e);
      }
      console.log(`[FlowUI] [Vids] 🎬 一键执行触发：剪贴板长度=${text.length}，以[开头=${text.startsWith("[")}，当前列表任务数=${Array.isArray(state.tasks) ? state.tasks.length : 0}`);

      if (text && text.startsWith("[")) {
        let parsedList = null;
        try {
          parsedList = JSON.parse(text);
        } catch (err) {
          showToast(`🎬 剪贴板 JSON 解析失败：${err.message}`, 5000);
          return;
        }
        if (Array.isArray(parsedList) && parsedList.length > 0) {
          state.tasks = [];
          state.taskRecord = {};
          state.activeTasksQueue = [];
          state.currentIndex = 0;
          state.currentLineIndex = 0;
          state.retryCount = 0;
          const added = importTaskList(parsedList);
          try { renderTable(); } catch (_) {}
          await saveState();
          closePanel();
          showToast(`🎬 [Vids 模式] 已导入 ${added} 个任务（无 50 积分限制），正在逐个上传图片并生成视频...`, 5000);
          startBatch();
          return;
        }
      }

      // 若剪贴板不是新 JSON，但当前列表已有待执行任务，则直接启动 Vids 逐个生成
      const hasPending = Array.isArray(state.tasks) && state.tasks.some(t =>
        getTaskPromptEntries(t).length > 0 && (!Array.isArray(t.status) || t.status.some(s => s !== "success"))
      );
      if (hasPending) {
        closePanel();
        showToast(`🎬 [Vids 模式] 开始执行列表中的 ${state.tasks.length} 个任务...`, 4000);
        startBatch();
        return;
      }

      await openPanel();
      openImportDialog();
      showToast("🎬 请先在 FlowCue 软件中点击「复制任务 JSON」，然后粘贴导入或再次点击 🎬 按钮", 6000);
    } catch (e) {
      console.error("[FlowUI] [Vids] 一键执行异常:", e);
      showToast(`🎬 Vids 一键执行出错：${e.message}`, 6000);
    } finally {
      quickRunBusy = false;
    }
  }

  function openImportDialog() {
    if (!importDialogEl) importDialogEl = document.getElementById("flow-import-dialog");
    if (!importDialogEl) {
      createUI();
      importDialogEl = document.getElementById("flow-import-dialog");
    }
    if (importDialogEl) {
      if (document.body && importDialogEl.parentNode !== document.body) {
        document.body.appendChild(importDialogEl);
      }
      importDialogEl.style.cssText = "position: fixed !important; top: 0 !important; left: 0 !important; width: 100vw !important; height: 100vh !important; background: rgba(0, 0, 0, 0.75) !important; backdrop-filter: blur(12px) !important; z-index: 2147483647 !important; display: flex !important; align-items: center !important; justify-content: center !important; opacity: 1 !important; pointer-events: auto !important;";
      importDialogEl.classList.add("active");
    }
    const txt = document.getElementById("flow-import-textarea");
    if (txt) {
      txt.value = "";
      try { txt.focus(); } catch (_) {}
    }
  }

  function closeImportDialog() {
    if (!importDialogEl) importDialogEl = document.getElementById("flow-import-dialog");
    if (importDialogEl) {
      importDialogEl.style.cssText = "display: none !important; opacity: 0 !important; pointer-events: none !important;";
      importDialogEl.classList.remove("active");
    }
  }

  function bindSettingsEvents() {
    const syncSetting = (elementId, settingKey) => {
      const el = document.getElementById(elementId);
      if (el) {
        el.addEventListener("change", (e) => {
          const val = parseInt(e.target.value, 10);
          if (!Number.isNaN(val) && val >= 0) {
            state.settings[settingKey] = val;
          }
          saveState();
        });
      }
    };

    syncSetting("cfg-interval", "interval");
    syncSetting("cfg-random", "intervalRandom");
    syncSetting("cfg-max4s", "maxLetterFor4s");
    syncSetting("cfg-max6s", "maxLetterFor6s");

    const toggleDrawerBtn = document.getElementById("btn-toggle-drawer");
    if (toggleDrawerBtn) {
      toggleDrawerBtn.addEventListener("click", () => {
        const drw = document.getElementById("flow-settings-drawer");
        if (drw) drw.classList.toggle("collapsed");
      });
    }
    const fwChkEl = document.getElementById("cfg-use-fixed-wait");
    const fwInpEl = document.getElementById("cfg-fixed-wait");
    if (fwChkEl) {
      fwChkEl.addEventListener("change", (e) => {
        state.settings.useFixedWait = !!e.target.checked;
        if (fwInpEl) fwInpEl.disabled = !state.settings.useFixedWait;
        saveState();
      });
    }
    if (fwInpEl) {
      fwInpEl.addEventListener("change", (e) => {
        const v = parseInt(e.target.value, 10);
        if (!Number.isNaN(v) && v >= 1) {
          state.settings.fixedWaitInterval = Math.min(600, v);
        }
        saveState();
      });
    }

    const syncSelect = (elementId, settingKey) => {
      const el = document.getElementById(elementId);
      if (el) {
        el.addEventListener("change", (e) => {
          state.settings[settingKey] = e.target.value;
          saveState();
        });
      }
    };

    syncSelect("cfg-aspect", "aspectRatio");
    syncSelect("cfg-model", "videoModel");
    syncSelect("cfg-resolution", "resolution");
    syncSelect("cfg-footagetype", "footageType");

    document.getElementById("btn-add-preset").addEventListener("click", () => {
      const name = prompt("请输入模板名称:");
      if (!name) return;
      const content = prompt("请输入模板内容（在要插入提示词的位置，用两个回车/换行符隔开）");
      if (content === null) return;
      state.presets.push({ name, content });
      saveState();
      renderPresetsList();
      renderTable();
    });
  }

  function renderPresetsList() {
    const container = document.getElementById("presets-list-container");
    if (!container) return;
    container.replaceChildren();
    state.presets.forEach((preset, index) => {
      const item = document.createElement("div");
      item.style.cssText = "display:flex; justify-content:space-between; align-items:center; background:rgba(255,255,255,0.03); padding:6px 12px; border-radius:6px; border:1px solid var(--flow-border-glass);";
      const nameSpan = document.createElement("span");
      nameSpan.style.cssText = "font-size:12px; font-weight:500;";
      nameSpan.textContent = String(preset?.name ?? "");
      const delBtn = document.createElement("button");
      delBtn.className = "flow-btn secondary";
      delBtn.style.cssText = "font-size:10px; padding:4px 8px; color:#ef4444; border-color:rgba(239,68,68,0.2);";
      delBtn.dataset.idx = String(index);
      delBtn.textContent = "删除";
      item.appendChild(nameSpan);
      item.appendChild(delBtn);
      delBtn.addEventListener("click", (e) => {
        const idx = parseInt(e.target.dataset.idx, 10);
        if (confirm(`确定删除模板 "${state.presets[idx].name}" 吗？`)) {
          state.presets.splice(idx, 1);
          saveState();
          renderPresetsList();
          renderTable();
        }
      });
      container.appendChild(item);
    });
  }

  // ----------------------------------------------------
  // 4. 加载页面图片
  // ----------------------------------------------------
  // 检查是否为 Google Flow 系统按钮/热键图标文字（排除取消收藏、更多选项等噪声，兼容简中/繁中/英文）
  function isSystemHotbarLabel(text) {
    if (!text || typeof text !== "string") return true;
    const t = text.trim().toLowerCase();
    const systemSet = new Set([
      "取消收藏", "收藏", "加入最愛", "移除最愛", "取消最愛", "favorite", "unfavorite", "add to favorites", "remove from favorites",
      "更多选项", "更多選項", "更多项目选项", "更多專案選項", "more_vert", "more options", "more project options",
      "image", "play_circle", "play_arrow", "download", "redo", "delete", "search", "filter_list", "add", "home", "help", "swap_horiz",
      "显示用户图片的图块", "顯示使用者圖像的圖塊", "顯示使用者圖片的圖塊", "tile showing user image", "user image tile",
      "生成的视频缩略图", "生成的影片縮圖", "generated video thumbnail", "video thumbnail",
      "图块", "圖塊", "tile", "重复使用提示词", "重複使用提示詞", "reuse prompt"
    ]);
    return systemSet.has(t);
  }

  // 精准提取媒体图块标题名称
  function extractTileDisplayName(container, imgEl) {
    if (!container) return "";

    const card = (typeof container.closest === "function"
      ? container.closest("flow-grid-tile-container, [data-tile-id], flow-tile, flow-media-tile")
      : null) || container;

    // 1. 最优先：明确的卡片标题元素（Google Flow 底部浮层文件名，优先在完整卡片节点内查找）
    const titleSel = ".footer-title, .tile-name, .tile-title, input.editable-text-input, [data-tile-title]";
    const titleEl = (typeof card.querySelector === "function" ? card.querySelector(titleSel) : null) ||
                    (typeof container.querySelector === "function" ? container.querySelector(titleSel) : null);
    if (titleEl) {
      const val = titleEl.value || titleEl.textContent?.trim();
      if (val && !isSystemHotbarLabel(val)) return val;
    }

    // 2. 宿主卡片的 aria-label（Google Flow 顶层容器通常带有完整文件名）
    const cardAria = card?.getAttribute?.("aria-label") || container.getAttribute?.("aria-label");
    if (cardAria && !isSystemHotbarLabel(cardAria)) {
      return cardAria.trim();
    }

    // 3. footer-left / hover-footer 区域（移除 mat-icon 等图标后的纯文件名）
    const footerSel = ".footer-left, .hover-footer, flow-tile-hover-footer";
    const footerLeft = (typeof card.querySelector === "function" ? card.querySelector(footerSel) : null) ||
                       (typeof container.querySelector === "function" ? container.querySelector(footerSel) : null);
    if (footerLeft) {
      if (typeof footerLeft.cloneNode === "function") {
        const clone = footerLeft.cloneNode(true);
        if (typeof clone.querySelectorAll === "function") {
          clone.querySelectorAll("mat-icon, svg, button").forEach(el => el.remove());
        }
        const val = clone.textContent?.trim();
        if (val && !isSystemHotbarLabel(val)) return val;
      } else {
        const val = footerLeft.textContent?.trim();
        if (val && !isSystemHotbarLabel(val)) return val;
      }
    }

    // 4. 卡片的 title 属性
    const cardTitle = card?.getAttribute?.("title") || container.getAttribute?.("title");
    if (cardTitle && !isSystemHotbarLabel(cardTitle)) return cardTitle.trim();

    // 5. 图片自身属性
    if (imgEl) {
      const imgTitle = imgEl.getAttribute?.("title") || imgEl.getAttribute?.("aria-label");
      if (imgTitle && !isSystemHotbarLabel(imgTitle)) return imgTitle.trim();
      if (imgEl.alt && !isSystemHotbarLabel(imgEl.alt)) {
        return imgEl.alt.trim();
      }
    }

    return "";
  }

  // 深度归一化图名辅助器
  function normalizeNameHelper(name) {
    if (!name || typeof name !== "string") return "";
    return name
      .toLowerCase()
      // 全角转半角 (如 （1） 转为 (1) )
      .replace(/[\uff01-\uff5e]/g, ch => String.fromCharCode(ch.charCodeAt(0) - 0xfee0))
      // 去除文件扩展名
      .replace(/\.(jpeg|jpg|png|webp|gif|bmp|mp4|mov)$/i, "")
      // 统一符号为空格
      .replace(/[()[\]{}（）【】_.\-\s]+/g, " ")
      .trim();
  }

  function cleanCompactName(name) {
    return normalizeNameHelper(name).replace(/\s+/g, "");
  }

  function extractSequenceIndex(name) {
    if (!name) return null;
    const norm = String(name)
      .replace(/[\uff01-\uff5e]/g, ch => String.fromCharCode(ch.charCodeAt(0) - 0xfee0))
      .replace(/\.(jpeg|jpg|png|webp|gif|bmp|mp4|mov)$/i, "");
    const m = norm.match(/(?:[a-zA-Z]+|[(_\-\s]|^)(\d{1,6})(?:[)_\-\s]|$)/);
    return m ? parseInt(m[1], 10) : null;
  }

  // 智能图名比对判定器（完全支持各种日期、格式、括号、序号、前后缀差异）
  function isImageNameMatch(targetName, pageName) {
    if (!targetName || !pageName) return false;

    const targetClean = cleanCompactName(targetName);
    const pageClean = cleanCompactName(pageName);

    if (!targetClean || !pageClean) return false;

    // 1. 紧凑形式完全一致
    if (targetClean === pageClean) return true;

    // 2. 检查序号一致性：若两者都有序号，但序号不相等，则严禁匹配！（例如 (3) 绝对不匹配 (6)）
    const targetSeq = extractSequenceIndex(targetName);
    const pageSeq = extractSequenceIndex(pageName);
    if (targetSeq !== null && pageSeq !== null && targetSeq !== pageSeq) {
      return false;
    }

    // 3. 包含匹配（且序号必须一致）
    if (targetClean.includes(pageClean) || pageClean.includes(targetClean)) {
      if (targetSeq !== null && pageSeq !== null) {
        return targetSeq === pageSeq;
      }
      return true;
    }

    // 4. 标准分词重叠匹配（去掉纯数字后关键词有交集）
    const targetNorm = normalizeNameHelper(targetName);
    const pageNorm = normalizeNameHelper(pageName);
    const targetWords = targetNorm.split(" ").filter(w => w.length >= 2 && !/^\d+$/.test(w));
    const pageWords = pageNorm.split(" ").filter(w => w.length >= 2 && !/^\d+$/.test(w));

    if (targetWords.length > 0 && pageWords.length > 0) {
      const hasCommon = targetWords.some(tw => pageWords.some(pw => tw.includes(pw) || pw.includes(tw)));
      if (hasCommon) {
        if (targetSeq !== null && pageSeq !== null) {
          return targetSeq === pageSeq;
        }
        return true;
      }
    }

    return false;
  }

  function scrollFlowGridToTop() {
    try {
      document.querySelectorAll(
        "flow-project-page cdk-virtual-scroll-viewport, cdk-virtual-scroll-viewport.tiles-container, .tiles-container, .virtual-scroll-container, flow-project-page .page-container"
      ).forEach(el => {
        if (el && typeof el.scrollTop === "number" && el.scrollTop > 0) {
          el.scrollTop = 0;
        }
      });
    } catch (_) {}
  }

  // 获取当前 Flow 合集/项目页面的所有已上传素材列表
  function getLoadedPageImages() {
    const images = [];
    const seenIds = new Set();

    // 1. 优先从所有图块容器中扫描（排除视频图块 flow-video-tile 与失败图块 flow-error-tile）
    const candidateContainers = document.querySelectorAll(
      "flow-grid-tile-container, " +
      "flow-image-tile, " +
      "flow-tile, " +
      "flow-media-tile, " +
      ".virtual-item-container:has(img), " +
      "[data-tile-id]"
    );

    const isIgnoredImg = (img, src) => {
      if (!src || src.startsWith("data:image/svg") || src.includes(".svg") || src.includes("googlelogo") || src.includes("avatar") || src.includes("favicon")) return true;
      if (/googleusercontent\.com\/a[-/]/i.test(src) || /lh\d+\.google\.com\/u\//i.test(src)) return true;
      if (img.classList?.contains?.("gb_4") || img.classList?.contains?.("gbii")) return true;
      if (img.closest("header, nav, flow-header, flow-header-user-icon, .header-user-button, .gb_X, .gbii, .cdk-overlay-container, #flow-batch-overlay, #flow-import-dialog")) return true;
      return false;
    };

    candidateContainers.forEach((container, idx) => {
      if (container.tagName === "FLOW-VIDEO-TILE" || container.querySelector?.("flow-video-tile") || container.closest?.("flow-video-tile")) return;
      if (container.tagName === "FLOW-ERROR-TILE" || container.querySelector?.("flow-error-tile") || container.closest?.("flow-error-tile")) return;
      const img = container.querySelector("img");
      if (!img || img.classList?.contains?.("thumbnail")) return;
      const src = img.src || img.getAttribute("src") || "";
      if (isIgnoredImg(img, src)) return;

      const displayName = extractTileDisplayName(container, img) || `素材图片_${idx + 1}`;
      const mediaId = img.getAttribute("data-media-id") || container.dataset?.tileId || container.closest("[data-tile-id]")?.dataset?.tileId;
      const nameMatch = src.match(/name=([0-9a-zA-Z_-]+)/) || src.match(/\/([0-9a-fA-F-]{36})/) || src.match(/key=([^&]+)/);
      const uniqueId = mediaId || (nameMatch ? nameMatch[1] : `img_${idx}_${src.substring(src.length - 16)}`);

      if (!seenIds.has(uniqueId)) {
        seenIds.add(uniqueId);
        images.push({
          id: uniqueId,
          primaryMediaKey: uniqueId,
          displayName: displayName,
          src: src
        });
      }
    });

    // 2. 降级兜底：扫描素材视口内的 img 元素（排除顶栏头像、视频与错误图块）
    if (!images.length) {
      document.querySelectorAll("cdk-virtual-scroll-viewport img, .tiles-container img, .virtual-scroll-container img").forEach((img, idx) => {
        if (img.classList?.contains?.("thumbnail") || img.closest("flow-video-tile, flow-error-tile")) return;
        const src = img.src || "";
        if (isIgnoredImg(img, src)) return;
        const r = img.getBoundingClientRect();
        if (r.width <= 60 || r.height <= 60) return;
        const card = img.closest("flow-grid-tile-container, [data-tile-id], mat-card, div") || img.parentElement;
        const displayName = extractTileDisplayName(card, img) || `页面素材_${idx + 1}`;
        const nameMatch = src.match(/name=([0-9a-zA-Z_-]+)/) || src.match(/\/([0-9a-fA-F-]{36})/) || src.match(/key=([^&]+)/);
        const uniqueId = nameMatch ? nameMatch[1] : `img_fallback_${idx}_${src.substring(src.length - 16)}`;
        if (!seenIds.has(uniqueId)) {
          seenIds.add(uniqueId);
          images.push({
            id: uniqueId,
            primaryMediaKey: uniqueId,
            displayName: displayName,
            src: src
          });
        }
      });
    }

    console.log(`[FlowUI] 读取到页面素材图片共 ${images.length} 张:`, images);
    return images;
  }

  // 按文件名优先匹配当前页面已有素材图块（带本地路径时严格按文件名匹配，无本地路径时允许回退模糊匹配）
  function findPageImageMatchForSlot(pageImages, localPath = "", fallbackName = "") {
    if (!Array.isArray(pageImages) || !pageImages.length) return null;
    const localName = getFilenameFromPath(localPath);
    const hasAbsLocalPath = /^([a-zA-Z]:[\\/]|\/|\\\\)/.test(String(localPath || ""));
    const exactMatched = pageImages.find(img =>
      (localName && (isExactAssetNameMatch(localName, img.displayName) || isStrictImageMatch(localName, img.displayName))) ||
      (fallbackName && (isExactAssetNameMatch(fallbackName, img.displayName) || isStrictImageMatch(fallbackName, img.displayName)))
    );
    if (exactMatched || hasAbsLocalPath) return exactMatched || null;
    return pageImages.find(img =>
      (fallbackName && isImageNameMatch(fallbackName, img.displayName)) ||
      (localName && isImageNameMatch(localName, img.displayName))
    ) || null;
  }

  function getValidatedRegisteredMediaKey(localPath, pageImages, entries) {
    const rawRegKey = getRegisteredMediaKey(localPath, entries);
    if (!rawRegKey || !Array.isArray(pageImages)) return "";
    return pageImages.some(i => i.id === rawRegKey || i.primaryMediaKey === rawRegKey) ? rawRegKey : "";
  }

  function loadPageImages() {
    const images = getLoadedPageImages();
    if (!images.length) {
      showToast("页面暂未识别到候选素材图片。请确认项目已有素材，或直接点击“导入外部配置”粘贴任务。");
      return;
    }

    // 对当前任务列表中未关联到缩略图的任务（含首帧与尾帧）以文件名优先进行自动匹配补齐
    const regEntries = getProjectUploadEntries();
    let autoResolvedCount = 0;
    state.tasks.forEach(task => {
      if (!task.image?.src) {
        const localPath = task.image?.localImagePath || task.local_image_path || "";
        const taskName = task.image?.targetName || task.image?.displayName || "";
        const localName = getFilenameFromPath(localPath);
        const matched = findPageImageMatchForSlot(images, localPath, taskName);
        if (matched) {
          const validRegKey = getValidatedRegisteredMediaKey(localPath, images, regEntries);
          task.image = {
            ...matched,
            id: validRegKey || matched.id,
            primaryMediaKey: validRegKey || matched.primaryMediaKey,
            src: matched.src,
            displayName: localName || task.image?.displayName || matched.displayName,
            localImagePath: localPath,
            targetName: task.image?.targetName || localName || taskName || ""
          };
          autoResolvedCount++;
        }
      }
      if (task.endImage && !task.endImage.src) {
        const endLocalPath = task.endImage.localImagePath || task.end_local_image_path || "";
        const endName = task.endImage.targetName || task.endImage.displayName || "";
        const endLocalName = getFilenameFromPath(endLocalPath);
        const matchedEnd = findPageImageMatchForSlot(images, endLocalPath, endName);
        if (matchedEnd) {
          const validRegEndKey = getValidatedRegisteredMediaKey(endLocalPath, images, regEntries);
          task.endImage = {
            ...matchedEnd,
            id: validRegEndKey || matchedEnd.id,
            primaryMediaKey: validRegEndKey || matchedEnd.primaryMediaKey,
            src: matchedEnd.src,
            displayName: endLocalName || task.endImage.displayName || matchedEnd.displayName,
            localImagePath: endLocalPath,
            targetName: task.endImage.targetName || endLocalName || endName || ""
          };
          autoResolvedCount++;
        }
      }
      if (Array.isArray(task.referenceImages) && task.referenceImages.length) {
        task.referenceImages.forEach(refImg => {
          if (!refImg || refImg.src) return;
          const rLocalPath = refImg.localImagePath || refImg.path || "";
          const rName = refImg.targetName || refImg.displayName || "";
          const rLocalName = getFilenameFromPath(rLocalPath);
          const matchedRef = findPageImageMatchForSlot(images, rLocalPath, rName);
          if (matchedRef) {
            const validRegRefKey = getValidatedRegisteredMediaKey(rLocalPath, images, regEntries);
            Object.assign(refImg, {
              ...matchedRef,
              id: validRegRefKey || matchedRef.id,
              primaryMediaKey: validRegRefKey || matchedRef.primaryMediaKey,
              src: matchedRef.src,
              displayName: rLocalName || refImg.displayName || matchedRef.displayName,
              localImagePath: rLocalPath,
              path: rLocalPath,
              targetName: refImg.targetName || rLocalName || rName || ""
            });
            autoResolvedCount++;
          }
        });
      }
    });

    const addedImageIds = new Set(state.tasks.map(t => t.image?.id).filter(Boolean));
    const newTasks = [];

    images.forEach(img => {
      if (!addedImageIds.has(img.id)) {
        newTasks.push({
          image: img,
          text: "",
          single_prompt: true,
          preset: state.presets[0]?.name || "无模版(直接填入)",
          footageType: state.settings.footageType,
          count: state.settings.defaultCount,
          status: [],
          message: [],
          downloaded: [],
          download_path: ""
        });
      }
    });

    if (newTasks.length > 0 || autoResolvedCount > 0) {
      if (newTasks.length > 0) state.tasks = [...state.tasks, ...newTasks];
      renderTable();
      saveState();
      showToast(`加载成功！新增 ${newTasks.length} 个任务，自动补全 ${autoResolvedCount} 个已有任务图块`);
    } else {
      showToast(`页面识别到 ${images.length} 张图片，任务列表已为最新`);
    }
  }

  // ----------------------------------------------------
  // 4.5 本地图片 → Flow 原生拖放上传（方案移植自 FlowStudio 插件）
  //   网页脚本伪造的 DragEvent/File 都是 isTrusted=false，Flow 不会接收；
  //   这里改由后台 chrome.debugger 发送 Input.dispatchDragEvent，
  //   把 JSON 中的 local_image_path 绝对路径作为「真实文件」拖入 Flow 工作区。
  // ----------------------------------------------------
  const UPLOAD_BATCH_SIZE = 10;
  const UPLOAD_CONFIRM_TIMEOUT_MS = 120000;
  let uploadInFlight = false;

  // 严格比对：避免模糊关键词匹配把「同人物不同编号」的图误判为已上传
  function isStrictImageMatch(targetName, pageName) {
    const a = cleanCompactName(targetName), b = cleanCompactName(pageName);
    if (!a || !b) return false;
    if (a === b) return true;
    // Flow 卡片名称可能被截断：较长的一方以较短一方开头，且较短一方足够长
    const [s, l] = a.length <= b.length ? [a, b] : [b, a];
    if (!(s.length >= 12 && l.startsWith(s))) return false;
    // 同一项目的图片名前缀几乎相同（只差结尾编号），结尾编号必须一致，否则会把 01 误判成 02
    const tailA = (a.match(/(\d+)$/) || [])[1] || "";
    const tailB = (b.match(/(\d+)$/) || [])[1] || "";
    return !!tailA && tailA === tailB;
  }

  function getAssetUploadName(asset, fallbackPath = "") {
    return getFilenameFromPath(asset?.localImagePath || fallbackPath || "") || asset?.targetName || asset?.displayName || "";
  }

  // 严格只拿权威目标文件名（本地路径文件名 > targetName > 无路径时的 displayName）与页面图块比对，
  // 彻底杜绝导入或渲染阶段的模糊匹配覆盖 displayName 后导致「自己和自己比对恒为 true」而漏传图片！
  function findStrictPageImageForAsset(asset, fallbackPath, pageImages) {
    const authName = getFilenameFromPath(asset?.localImagePath || fallbackPath || "") || asset?.targetName || "";
    const names = authName ? [authName] : [asset?.displayName].filter(Boolean);
    if (!names.length || !Array.isArray(pageImages) || !pageImages.length) return null;
    return pageImages.find(img => names.some(n => isExactAssetNameMatch(n, img.displayName) || isStrictImageMatch(n, img.displayName))) || null;
  }

  function getTaskUploadName(task) {
    return getAssetUploadName(task?.image, task?.local_image_path || "");
  }

  function findStrictPageImage(task, pageImages) {
    return findStrictPageImageForAsset(task?.image, task?.local_image_path || "", pageImages);
  }

  // ----------------------------------------------------
  // 上传登记表（防重复上传 + 防跨项目同名旧图误跳过）
  //   问题 1：部分浏览器 / 英文界面下 Flow 素材卡片不显示文件名，按名称比对找不到会导致重复拖放。
  //   问题 2：每日多个不同项目的本地素材常使用相同编号（如 FC0001.jpg ~ FC0110.jpg），
  //          在复用的旧 Flow 项目页面里若已有前一天遗留的同名 FC0033.jpg，仅靠文件名比对会误判为“已上传”而彻底跳过上传！
  //   方案：按「Flow 项目 ID + 本地完整路径」登记每次上传（有效期 14 天）；
  //        只有本完整路径已在当前 Flow 项目确认上传过（或全新空白项目手动拖入），才跳过上传！
  // ----------------------------------------------------
  const UPLOAD_REGISTRY_KEY = "flowcue_upload_registry_v1";
  const UPLOAD_REGISTRY_TTL_MS = 14 * 24 * 60 * 60 * 1000;

  function getProjectKey() {
    const m = location.pathname.match(/\/project\/([^/?#]+)/);
    return m ? m[1] : "";
  }
  function readUploadRegistry() {
    try { return JSON.parse(localStorage.getItem(UPLOAD_REGISTRY_KEY) || "{}") || {}; } catch (_) { return {}; }
  }
  function writeUploadRegistry(reg) {
    try { localStorage.setItem(UPLOAD_REGISTRY_KEY, JSON.stringify(reg)); } catch (_) {}
  }
  function getProjectUploadEntries() {
    const pk = getProjectKey();
    if (!pk) return {};
    const reg = readUploadRegistry();
    const proj = reg[pk] || {};
    const now = Date.now();
    let changed = false;
    Object.keys(proj).forEach(k => { if (!proj[k] || now - (proj[k].t || 0) > UPLOAD_REGISTRY_TTL_MS) { delete proj[k]; changed = true; } });
    if (changed) { reg[pk] = proj; writeUploadRegistry(reg); }
    return proj;
  }
  function registerUploads(paths, info) {
    const pk = getProjectKey();
    if (!pk || !paths || !paths.length) return;
    const reg = readUploadRegistry();
    const proj = reg[pk] || {};
    const now = Date.now();
    paths.forEach(p => {
      const k = String(p || "").trim().toLowerCase();
      if (!k) return;
      if (info.state === "pending" && proj[k] && proj[k].state === "confirmed") return; // 不降级
      const prevMediaKey = proj[k]?.mediaKey || "";
      proj[k] = {
        ...info,
        name: info.name || getFilenameFromPath(p) || proj[k]?.name || "",
        mediaKey: info.mediaKey || prevMediaKey,
        t: now
      };
    });
    reg[pk] = proj;
    writeUploadRegistry(reg);
  }
  function clearProjectUploadRegistry() {
    const pk = getProjectKey();
    if (!pk) return;
    const reg = readUploadRegistry();
    delete reg[pk];
    writeUploadRegistry(reg);
  }

  // 检查当前 Flow 项目 DOM 是否仍存在任何实时媒体图块（兼顾虚拟滚动：可能当前视口全是视频图块而图片图块为 0）
  function hasLiveDomMediaTiles(pageImages) {
    if (Array.isArray(pageImages) && pageImages.length > 0) return true;
    const countOrImgs = typeof pageImages === "number" ? pageImages : 0;
    if (countOrImgs > 0) return true;
    return document.querySelectorAll(
      "flow-video-tile, flow-image-tile, flow-pending-tile, flow-tile, flow-media-tile, [data-tile-id], cdk-virtual-scroll-viewport video, .tiles-container video"
    ).length > 0;
  }

  function getRegisteredMediaKey(path, entries) {
    if (!path) return "";
    const e = (entries || getProjectUploadEntries())[String(path || "").trim().toLowerCase()];
    return (e && e.state === "confirmed" && e.mediaKey) ? String(e.mediaKey) : "";
  }

  // 当页面可能存在虚拟滚动未挂载图块或无文件名的旧图块时，才允许仅凭登记表跳过；只要页面图块可读，一律以文件名检测为准
  function mayHaveUnmountedOrUnnamedTiles(pageImages) {
    const list = Array.isArray(pageImages) ? pageImages : [];
    if (list.length >= 12) return true;
    if (list.some(i => /^(素材图片|页面素材)_\d+$/.test(String(i?.displayName || "")))) return true;
    if (document.querySelectorAll("flow-video-tile, cdk-virtual-scroll-viewport video, .tiles-container video").length > 0) return true;
    return false;
  }

  // 登记表判断该具体本地路径是否已经在当前 Flow 项目中确认上传过
  function isRegisteredInFlow(path, pageImagesOrCount, entries) {
    const e = (entries || getProjectUploadEntries())[String(path || "").trim().toLowerCase()];
    if (!e) return false;
    if (e.state === "confirmed") return hasLiveDomMediaTiles(pageImagesOrCount); // 页面所有媒体被清空后允许重新上传
    return false; // pending：拖放过但未确认，不能当作已上传
  }

  // 图块稳定标识（优先媒体 ID / 链接中的 UUID），用于判断「拖放后真正新增了几张图」
  function imageStableKey(img) {
    if (img.id && !String(img.id).startsWith("img_")) return String(img.id);
    const s = String(img.src || "");
    const m = s.match(/name=([0-9a-zA-Z_-]+)/) || s.match(/\/([0-9a-fA-F-]{36})/);
    return m ? m[1] : s.split("?")[0];
  }
  function snapshotImageKeys(imgs) { return new Set(imgs.map(imageStableKey)); }
  // 只有「新出现的图块数」和「图块总数增量」都 ≥ 拖放数量时才算数量确认（防止懒加载/重渲染造成假成功）
  function newTilesConfirmed(beforeKeys, beforeLen, imgs, dispatchedCount) {
    const fresh = imgs.filter(i => !beforeKeys.has(imageStableKey(i))).length;
    return dispatchedCount > 0 && fresh >= dispatchedCount && (imgs.length - beforeLen) >= dispatchedCount;
  }

  // 严禁按换行符拆分多任务：无论任何模式，一条任务中的完整文本（含任意换行符）始终只作为 1 个任务执行
  function getTaskPromptEntries(task) {
    if (!task) return [];
    const raw = String(task.text || "").trim();
    return raw ? [raw] : [];
  }

  // 找出「有本地路径但当前 Flow 项目尚未确认上传该本地文件」的任务图片（支持多参考图数组及首尾帧）
  // 以图片名字为主：只要当前 Flow 页面已存在同名图块，直接重新检测确认并跳过重复上传，不再重新上传第二份
  function getTasksNeedingUpload(rowFilter = null, { respectRegistry = true, requireRegistryForLocalPath = false } = {}) {
    scrollFlowGridToTop();
    const pageImages = getLoadedPageImages();
    const allRegEntries = getProjectUploadEntries();
    const regEntries = respectRegistry ? allRegEntries : {};
    const out = [];
    let skippedRegistryCount = 0;
    let skippedManualPageCount = 0;
    let noLocalPathCount = 0;

    state.tasks.forEach((task, idx) => {
      if (rowFilter !== null && idx !== rowFilter) return;
      if (!getTaskPromptEntries(task).length) return;
      if ((task.status || []).length && task.status.every(s => s === "success")) return;
      const slots = (Array.isArray(task.referenceImages) && task.referenceImages.length > 0)
        ? task.referenceImages.map((rImg, rIdx) => ({
            asset: rImg,
            fallbackPath: rImg?.localImagePath || rImg?.path || "",
            role: `ref_${rIdx + 1}`
          }))
        : [
            { asset: task.image, fallbackPath: task.local_image_path || "", role: "start" },
            { asset: task.endImage, fallbackPath: task.end_local_image_path || "", role: "end" }
          ];
      if (Array.isArray(task.referenceImages) && task.referenceImages.length > 0 && (task.endImage || task.end_local_image_path)) {
        slots.push({ asset: task.endImage, fallbackPath: task.end_local_image_path || "", role: "end" });
      }
      slots.forEach(({ asset, fallbackPath, role }) => {
        if (!asset && !fallbackPath) return;
        const path = String(asset?.localImagePath || fallbackPath || "").trim();
        if (!path || !/^([a-zA-Z]:[\\/]|\/|\\\\)/.test(path)) {
          noLocalPathCount++;
          return; // 必须是本地绝对路径
        }
        const matchedOnPage = findStrictPageImageForAsset(asset, fallbackPath, pageImages);
        if (matchedOnPage) {
          if (asset && !asset.src) {
            asset.src = matchedOnPage.src;
            asset.id = asset.id || matchedOnPage.id;
            asset.primaryMediaKey = asset.primaryMediaKey || matchedOnPage.primaryMediaKey;
          }
          registerUploads([path], {
            state: "confirmed",
            mediaKey: matchedOnPage.primaryMediaKey || matchedOnPage.id || ""
          });
          skippedManualPageCount++;
          console.log(`[FlowUpload] 页面已检测到同名素材 "${matchedOnPage.displayName}"(${role})，直接确认跳过重复上传: ${path}`);
          return;
        }
        if (respectRegistry && mayHaveUnmountedOrUnnamedTiles(pageImages) && isRegisteredInFlow(path, pageImages, regEntries)) {
          skippedRegistryCount++;
          console.log(`[FlowUpload] 登记表确认当前项目已上传过本路径(${role})，跳过重复上传: ${path}`);
          return;
        }
        out.push({ idx, task, asset, fallbackPath, role, path, name: getAssetUploadName(asset, fallbackPath) });
      });
    });

    // 同一张图被多个任务或首尾帧共用时只上传一次
    const seen = new Set();
    const deduped = out.filter(x => { const k = x.path.toLowerCase(); if (seen.has(k)) return false; seen.add(k); return true; });
    console.log(`[FlowUpload] 上传预检汇总: 待上传=${deduped.length} 张, 登记表已传跳过=${skippedRegistryCount}, 页面同名跳过=${skippedManualPageCount}, 无本地路径=${noLocalPathCount}`);
    return deduped;
  }

  // 将 DataURL 转为浏览器 File 对象（供 chrome.debugger 被占用/限制时的备用文件选择器上传使用）
  function dataUrlToFileObj(dataUrl, fileName) {
    if (!dataUrl || !String(dataUrl).startsWith("data:")) return null;
    const parts = String(dataUrl).split(",");
    if (parts.length < 2) return null;
    const mimeMatch = parts[0].match(/data:([^;]+)/i);
    const mime = mimeMatch ? mimeMatch[1] : "image/jpeg";
    const bin = atob(parts[1]);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new File([bytes], fileName || "image.jpg", { type: mime });
  }

  // 依次从：任务内嵌 DataURL → 桌面端软件 WebSocket → 插件后台 file:// 读取本地图片字节并构造 File
  async function loadLocalImageAsFile(path, fallbackName = "", existingSrc = "") {
    const fileName = fallbackName || getFilenameFromPath(path) || "image.jpg";
    if (existingSrc && String(existingSrc).startsWith("data:image/")) {
      const f = dataUrlToFileObj(existingSrc, fileName);
      if (f) return f;
    }
    if (typeof desktopLocalImageReader === "function") {
      try {
        const wsRes = await desktopLocalImageReader(path);
        if (wsRes && wsRes.success && wsRes.data_url) {
          const f = dataUrlToFileObj(wsRes.data_url, wsRes.name || fileName);
          if (f) return f;
        }
      } catch (_) {}
    }
    try {
      const bgRes = await sendToExtension("readLocalImage", { path });
      if (bgRes && bgRes.ok && bgRes.dataUrl) {
        const f = dataUrlToFileObj(bgRes.dataUrl, bgRes.name || fileName);
        if (f) return f;
      }
    } catch (_) {}
    return null;
  }

  const FLOW_UPLOAD_INPUT_ATTR = "data-flowcue-upload-target";

  function clearFlowUploadInputMarkers() {
    document.querySelectorAll(`input[${FLOW_UPLOAD_INPUT_ATTR}]`).forEach(el => {
      try { el.removeAttribute(FLOW_UPLOAD_INPUT_ATTR); } catch (_) {}
    });
  }

  function findPageFileInput() {
    const inputs = Array.from(document.querySelectorAll("input[type='file']"))
      .filter(inp => !inp.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog, #flow-batch-fab"));
    return inputs.find(inp => !inp.accept || /image|jpg|jpeg|png|webp|\*/i.test(inp.accept)) || inputs[0] || null;
  }

  function dismissOpenFlowMenus() {
    try {
      const backdrop = document.querySelector(".cdk-overlay-container .cdk-overlay-backdrop");
      if (backdrop && typeof backdrop.click === "function") backdrop.click();
    } catch (_) {}
    try {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
    } catch (_) {}
  }

  // 获取 Flow 或 Vids 页面真实 <input type="file"> 控件（兼容新版顶部「添加媒体菜单」与 xapFileSelectorTrigger 懒挂载）
  async function acquireFlowPageFileInput() {
    clearFlowUploadInputMarkers();
    let openedMenu = false;
    let fileInput = findPageFileInput();

    if (!fileInput) {
      let capturedInput = null;
      const origClick = HTMLInputElement.prototype.click;
      HTMLInputElement.prototype.click = function () {
        if (this && this.type === "file" && !this.closest?.("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog, #flow-batch-fab")) {
          capturedInput = this;
          return;
        }
        return origClick.apply(this, arguments);
      };

      try {
        // 1. 新版 Google Flow 顶部栏「添加媒体菜单」触发器 -> 打开 mat-menu -> 触发 xapFileSelectorTrigger 或 上传菜单项
        const addMediaTrigger =
          document.querySelector("flow-tile-view-header button[aria-label*='添加媒体'], flow-tile-view-header button[mattooltip*='添加媒体'], flow-tile-view-header button[aria-label*='新增媒體'], flow-tile-view-header button[mattooltip*='新增媒體'], flow-tile-view-header button[aria-label*='Add media' i], flow-tile-view-header button[mattooltip*='Add media' i]") ||
          document.querySelector("button[aria-label='添加媒体菜单'], button[mattooltip='添加媒体']") ||
          Array.from(document.querySelectorAll("flow-tile-view-header button[aria-haspopup='menu']")).find(b => {
            const ic = (b.querySelector("mat-icon")?.textContent || "").trim().toLowerCase();
            return ic === "add";
          });
        if (addMediaTrigger) {
          simulateClick(addMediaTrigger);
          openedMenu = true;
          await delay(280);

          const menuItem =
            document.querySelector(".cdk-overlay-container flow-menu-item[xapfileselectortrigger], .cdk-overlay-container [xapfileselectortrigger]") ||
            document.querySelector(".cdk-overlay-container flow-menu-item[icon='upload']") ||
            Array.from(document.querySelectorAll(".cdk-overlay-container flow-menu-item, .cdk-overlay-container [role='menuitem'], .cdk-overlay-container button")).find(el => {
              const t = ((el.textContent || "") + " " + (el.getAttribute("aria-label") || "") + " " + (el.getAttribute("label") || "") + " " + (el.getAttribute("icon") || "")).trim();
              if (/(粘贴|paste|文件夹|folder|集合|collection|角色|character)/i.test(t)) return false;
              return /(上传|上傳|upload|from\s*computer|device)/i.test(t);
            });

          if (menuItem) {
            // xapFileSelectorTrigger (W8/Yod) 仅在 mouseover 或 focus 后才创建并挂载隐藏 <input type="file">
            try { menuItem.dispatchEvent(new MouseEvent("mouseover", { bubbles: true, cancelable: true, view: window })); } catch (_) {}
            try { menuItem.dispatchEvent(new MouseEvent("mouseenter", { bubbles: false, cancelable: true, view: window })); } catch (_) {}
            try { menuItem.dispatchEvent(new FocusEvent("focus", { bubbles: false })); } catch (_) {}
            await delay(100);
            fileInput = capturedInput || findPageFileInput();

            if (!fileInput) {
              // flow-menu-item (_.rT) 仅在 target === currentTarget 时触发 itemClick -> _.zR
              try {
                menuItem.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }));
              } catch (_) {
                simulateClick(menuItem);
              }
              await delay(160);
              fileInput = capturedInput || findPageFileInput();
            }
            if (!fileInput && typeof menuItem.querySelector === "function") {
              const innerBtn = menuItem.querySelector("button, [role='menuitem']");
              if (innerBtn) {
                simulateClick(innerBtn);
                await delay(160);
                fileInput = capturedInput || findPageFileInput();
              }
            }
          }
        }

        // 2. 兼容输入框左下角 flow-add-menu 或页面上直接可见的非菜单类上传按钮（如 Vids）
        if (!fileInput) {
          const addBtn = document.querySelector("flow-add-menu button.add-menu-trigger, flow-add-menu button, button.add-menu-trigger");
          if (addBtn) {
            simulateClick(addBtn);
            openedMenu = true;
            await delay(350);
            const menuUpload = Array.from(document.querySelectorAll(".cdk-overlay-container [role='menuitem'], .cdk-overlay-container flow-menu-item, .cdk-overlay-container button")).find(b => {
              const t = ((b.textContent || "") + " " + (b.getAttribute("aria-label") || "") + " " + (b.getAttribute("label") || "")).trim();
              if (/(粘贴|paste|文件夹|folder|集合|collection)/i.test(t)) return false;
              return /(上传|上傳|upload|computer|device|本地)/i.test(t);
            });
            if (menuUpload) {
              try { menuUpload.dispatchEvent(new MouseEvent("mouseover", { bubbles: true, cancelable: true, view: window })); } catch (_) {}
              try { menuUpload.dispatchEvent(new FocusEvent("focus", { bubbles: false })); } catch (_) {}
              await delay(80);
              fileInput = capturedInput || findPageFileInput();
              if (!fileInput) {
                try {
                  menuUpload.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }));
                } catch (_) {
                  simulateClick(menuUpload);
                }
                await delay(180);
              }
            }
          }
        }

        if (!fileInput) {
          const directUploadBtns = Array.from(document.querySelectorAll("button, [role='button'], [role='menuitem']")).filter(b => {
            if (b.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog, #flow-batch-fab, flow-tile-view-header")) return false;
            if (b.hasAttribute("aria-haspopup")) return false;
            const t = ((b.textContent || "") + " " + (b.getAttribute("aria-label") || "")).trim();
            return /(上传|上傳|新增媒体|新增媒體|upload|add\s*media|from\s*computer|device)/i.test(t);
          });
          if (directUploadBtns.length) {
            simulateClick(directUploadBtns[0]);
            await delay(300);
          }
        }
      } finally {
        HTMLInputElement.prototype.click = origClick;
      }

      fileInput = fileInput || capturedInput || findPageFileInput();
    }

    if (fileInput) {
      if (!fileInput.isConnected && document.body) {
        try {
          fileInput.style.setProperty("display", "none", "important");
          document.body.appendChild(fileInput);
        } catch (_) {}
      }
      try { fileInput.setAttribute(FLOW_UPLOAD_INPUT_ATTR, "1"); } catch (_) {}
    } else if (openedMenu) {
      dismissOpenFlowMenus();
    }

    let cleaned = false;
    const cleanup = async () => {
      if (cleaned) return;
      cleaned = true;
      try { fileInput?.removeAttribute?.(FLOW_UPLOAD_INPUT_ATTR); } catch (_) {}
      clearFlowUploadInputMarkers();
      if (openedMenu) {
        await delay(100);
        dismissOpenFlowMenus();
      }
    };

    return { fileInput, cleanup, openedMenu };
  }

  // 向新版 Flow 全局拖放服务 (_.TY + flow-project-page) 同步派发带真实 File 的拖放事件（零菜单、零异步间隔、不被用户鼠标打断）
  function tryUploadFilesViaSyntheticFlowDrop(files) {
    if (!Array.isArray(files) || !files.length) return { ok: false, error: "无待拖放文件" };
    const pageEl = document.querySelector("flow-project-page");
    if (!pageEl) return { ok: false, error: "未找到 flow-project-page 拖放宿主" };
    try {
      // 先重置 Flow _.TY 拖放状态机可能残留的悬停状态，避免前一次拖拽或用户鼠标移动留下脏状态
      try {
        const resetEv = (typeof DragEvent === "function")
          ? new DragEvent("dragleave", { bubbles: true, cancelable: true, composed: true, relatedTarget: null })
          : Object.assign(new Event("dragleave", { bubbles: true, cancelable: true, composed: true }), { relatedTarget: null });
        document.dispatchEvent(resetEv);
      } catch (_) {}

      const dt = new DataTransfer();
      files.forEach(f => dt.items.add(f));
      const pt = findFlowDropPoint();
      const baseInit = {
        bubbles: true,
        cancelable: true,
        composed: true,
        dataTransfer: dt,
        clientX: pt.x,
        clientY: pt.y
      };
      const mkDrag = (type) => {
        let ev = null;
        if (typeof DragEvent === "function") {
          try { ev = new DragEvent(type, baseInit); } catch (_) { ev = null; }
        }
        if (!ev || !ev.dataTransfer || !ev.dataTransfer.files || ev.dataTransfer.files.length !== files.length) {
          ev = new Event(type, { bubbles: true, cancelable: true, composed: true });
          try {
            Object.defineProperty(ev, "dataTransfer", { value: dt, configurable: true });
            Object.defineProperty(ev, "clientX", { value: pt.x, configurable: true });
            Object.defineProperty(ev, "clientY", { value: pt.y, configurable: true });
          } catch (_) {
            ev.dataTransfer = dt;
            ev.clientX = pt.x;
            ev.clientY = pt.y;
          }
        }
        return ev;
      };
      pageEl.dispatchEvent(mkDrag("dragenter"));
      pageEl.dispatchEvent(mkDrag("dragover"));
      pageEl.dispatchEvent(mkDrag("drop"));
      console.log(`[FlowUpload] ✅ 已向 <flow-project-page> 同步派发 ${files.length} 张图片 DragEvent @(${pt.x}, ${pt.y})`);
      return { ok: true, count: files.length, method: "synthetic_flow_page_drop" };
    } catch (e) {
      return { ok: false, error: String(e?.message || e) };
    }
  }

  // 零 debugger 备用上传通道：通过页面 <input type="file"> 或 <flow-project-page> 同步拖放注入真实文件字节
  async function tryUploadFilesViaPageInput(items, { allowSyntheticDropFallback = true } = {}) {
    if (!Array.isArray(items) || !items.length) return { ok: false, error: "无待上传文件" };
    const files = [];
    for (const it of items) {
      const p = typeof it === "string" ? it : it.path;
      const nm = typeof it === "string" ? getFilenameFromPath(it) : (it.name || getFilenameFromPath(it.path));
      const src = typeof it === "object" ? (it.asset?.src || "") : "";
      const f = await loadLocalImageAsFile(p, nm, src);
      if (!f) {
        return { ok: false, error: `无法读取本地图片字节 (${nm})，请确认 FlowCue 软件已连接或在扩展详情开启「允许访问文件网址」` };
      }
      files.push(f);
    }

    const acquired = await acquireFlowPageFileInput();
    const cleanups = [acquired.cleanup];
    const { fileInput } = acquired;

    if (fileInput) {
      try {
        if (fileInput.multiple || files.length === 1) {
          const dt = new DataTransfer();
          files.forEach(f => dt.items.add(f));
          fileInput.files = dt.files;
          fileInput.dispatchEvent(new Event("input", { bubbles: true }));
          fileInput.dispatchEvent(new Event("change", { bubbles: true }));
          // 等待 Flow 菜单指令的 _.TR 文件读取/校验完成后再关闭菜单，避免多图在校验中途因菜单销毁而仅传第 1 张
          await delay(1200);
        } else {
          for (let fi = 0; fi < files.length; fi++) {
            let targetInp = fileInput;
            if (fi > 0) {
              targetInp = findPageFileInput();
              if (!targetInp) {
                const nextAcq = await acquireFlowPageFileInput();
                cleanups.push(nextAcq.cleanup);
                targetInp = nextAcq.fileInput;
              }
              targetInp = targetInp || fileInput;
            }
            const dt = new DataTransfer();
            dt.items.add(files[fi]);
            targetInp.files = dt.files;
            targetInp.dispatchEvent(new Event("input", { bubbles: true }));
            targetInp.dispatchEvent(new Event("change", { bubbles: true }));
            await delay(450);
          }
          await delay(800);
        }
        console.log(`[FlowUpload] ✅ 已通过页面文件控件注入 ${files.length} 张图片`);
        return { ok: true, count: files.length, method: "page_file_input_fallback" };
      } catch (e) {
        for (const fn of cleanups) {
          try { await fn(); } catch (_) {}
        }
        if (allowSyntheticDropFallback && document.querySelector("flow-project-page")) {
          const dropRes = tryUploadFilesViaSyntheticFlowDrop(files);
          if (dropRes.ok) return dropRes;
        }
        return { ok: false, error: String(e?.message || e) };
      } finally {
        for (const fn of cleanups) {
          try { await fn(); } catch (_) {}
        }
      }
    }

    for (const fn of cleanups) {
      try { await fn(); } catch (_) {}
    }
    if (allowSyntheticDropFallback && document.querySelector("flow-project-page")) {
      const dropRes = tryUploadFilesViaSyntheticFlowDrop(files);
      if (dropRes.ok) return dropRes;
      return { ok: false, error: `页面未找到文件上传控件且同步拖放失败: ${dropRes.error || ""}` };
    }
    return { ok: false, error: "页面未找到可用的文件上传控件 (<input type='file'>)" };
  }

  // 定位 Flow 安全且不受顶栏/提示框/侧边栏遮挡的拖放坐标（确保 elementFromPoint 命中 flow-project-page 内的 HTMLElement）
  function findFlowDropPoint() {
    const vw = window.innerWidth || 1280;
    const vh = window.innerHeight || 720;
    const clampPt = (x, y) => ({
      x: Math.max(16, Math.min(vw - 16, Math.round(x))),
      y: Math.max(16, Math.min(vh - 16, Math.round(y)))
    });

    const isSafeFlowTarget = (x, y) => {
      if (typeof document.elementFromPoint !== "function") return true;
      const el = document.elementFromPoint(x, y);
      if (!el) return false;
      if (typeof HTMLElement !== "undefined" && !(el instanceof HTMLElement)) return false;
      if (el.closest("#flow-batch-overlay, #flow-batch-panel, #flow-import-dialog, #flow-alarm-dialog, #flow-batch-fab, flow-prompt-box, flow-tile-view-header, mat-sidenav")) {
        return false;
      }
      return !document.querySelector("flow-project-page") || !!el.closest("flow-project-page");
    };

    const gridEl = document.querySelector(
      "flow-project-page .grid-area-wrapper, flow-project-page .page-container, flow-project-page cdk-virtual-scroll-viewport, flow-project-page"
    );
    if (gridEl) {
      const r = gridEl.getBoundingClientRect();
      if (r.width > 40 && r.height > 40) {
        let leftBound = Math.max(16, r.left + 16);
        let rightBound = Math.min(vw - 16, r.right - 16);
        let topBound = Math.max(16, r.top + 16);
        let bottomBound = Math.min(vh - 16, r.bottom - 16);

        const hdrEl = document.querySelector("flow-tile-view-header header, flow-tile-view-header");
        if (hdrEl) {
          const hr = hdrEl.getBoundingClientRect();
          if (hr.height > 0 && hr.top < vh * 0.5) topBound = Math.max(topBound, hr.bottom + 16);
        }
        const promptEl = document.querySelector("flow-prompt-box, .prompt-box-container");
        if (promptEl) {
          const pr = promptEl.getBoundingClientRect();
          if (pr.height > 0 && pr.top > topBound + 40) bottomBound = Math.min(bottomBound, pr.top - 20);
        }
        const sidenavEl = document.querySelector("mat-sidenav");
        if (sidenavEl && sidenavEl.offsetParent !== null) {
          const sr = sidenavEl.getBoundingClientRect();
          if (sr.width > 20 && sr.right < vw * 0.55) leftBound = Math.max(leftBound, sr.right + 16);
        }

        if (rightBound > leftBound + 20 && bottomBound > topBound + 20) {
          const w = rightBound - leftBound;
          const h = bottomBound - topBound;
          const candidates = [
            clampPt(leftBound + w * 0.5, topBound + h * 0.45),
            clampPt(leftBound + w * 0.5, topBound + h * 0.30),
            clampPt(leftBound + w * 0.25, topBound + h * 0.45),
            clampPt(leftBound + w * 0.75, topBound + h * 0.45),
            clampPt(leftBound + w * 0.5, topBound + Math.min(48, h * 0.25))
          ];
          for (const c of candidates) {
            if (isSafeFlowTarget(c.x, c.y)) {
              return { x: c.x, y: c.y, source: "flow_safe_area" };
            }
          }
          return { ...candidates[0], source: "flow_safe_area_fallback" };
        }
      }
    }

    const fb = clampPt(vw * 0.5, vh * 0.32);
    return { ...fb, source: "workspace_fallback" };
  }

  // 上传期间必须隐藏插件的全屏遮罩与面板，否则原生拖放会落在插件面板上而不是 Flow 页面
  function setOverlayHiddenForUpload(hidden) {
    const ids = ["flow-batch-overlay", "flow-batch-panel", "flow-import-dialog", "flow-batch-fab"];
    ids.forEach(id => {
      const el = document.getElementById(id);
      if (!el) return;
      if (hidden) {
        el.dataset.uploadPrevVisibility = el.style.getPropertyValue("visibility") || "";
        el.dataset.uploadPrevPointerEvents = el.style.getPropertyValue("pointer-events") || "";
        el.style.setProperty("visibility", "hidden", "important");
        el.style.setProperty("pointer-events", "none", "important");
      } else {
        const prevVis = el.dataset.uploadPrevVisibility;
        const prevPe = el.dataset.uploadPrevPointerEvents;
        if (prevVis) el.style.setProperty("visibility", prevVis, "important"); else el.style.removeProperty("visibility");
        if (prevPe) el.style.setProperty("pointer-events", prevPe, "important"); else el.style.removeProperty("pointer-events");
        delete el.dataset.uploadPrevVisibility;
        delete el.dataset.uploadPrevPointerEvents;
      }
    });
  }

  // 短期探测：判断当前这批文件上传后，Flow 页面是否已真实响应（出现 pending-tile / 新增图片图块 / 空状态解除）
  async function waitForFlowUploadSignal(beforeCount, beforeKeys, timeoutMs = 6500, expectedCount = 1) {
    const start = Date.now();
    let firstSignalAt = 0;
    while (Date.now() - start < timeoutMs) {
      if (isStopRequested) return false;
      scrollFlowGridToTop();
      const pendingTiles = document.querySelectorAll("flow-pending-tile").length;
      const imgs = getLoadedPageImages();
      const freshCount = beforeKeys
        ? imgs.filter(img => !beforeKeys.has(imageStableKey(img))).length
        : Math.max(0, imgs.length - beforeCount);
      const hasEmptyCleared = beforeCount === 0 && !!document.querySelector("cdk-virtual-scroll-viewport.tiles-container:not(.is-empty)");
      const hasAnySignal = pendingTiles > 0 || freshCount > 0 || imgs.length > beforeCount || hasEmptyCleared;

      if (hasAnySignal) {
        if (expectedCount <= 1 || (pendingTiles + freshCount) >= expectedCount) {
          return true;
        }
        if (!firstSignalAt) firstSignalAt = Date.now();
        if (Date.now() - firstSignalAt >= 1200) {
          return true;
        }
      }
      await delay(300);
    }
    return firstSignalAt > 0;
  }

  // 三级级联上传调度（优先零菜单/零 debugger 同步 DragEvent → 再试零菜单安全坐标原生拖放 → 最后才回退菜单文件控件）
  async function uploadChunkToFlowWithVerify(chunkItemsOrPaths, beforeCount, beforeKeys, { respectRegistry = true, deadlineMs = 0 } = {}) {
    const items = chunkItemsOrPaths.map(it => typeof it === "string" ? { path: it, name: getFilenameFromPath(it) } : it);
    const paths = items.map(it => it.path).filter(Boolean);
    const errors = [];
    let anyDispatchedWithoutThrow = false;
    let debuggerUnavailable = false;
    let triedSyntheticDrop = false;

    const remainingBudget = (capMs) => {
      if (!deadlineMs) return capMs;
      return Math.max(0, Math.min(capMs, deadlineMs - Date.now()));
    };
    const hasBudget = () => !deadlineMs || Date.now() < deadlineMs;

    // 通道 1（新版 Flow 首选）：零菜单、零 debugger、抗用户鼠标打断的 <flow-project-page> 同步 DragEvent
    // 不点击顶部「+」菜单、不触发 3s 菜单停顿、不抢占焦点，窗口被遮挡或用户点击鼠标时也能稳定直传
    if (document.querySelector("flow-project-page") && items.length && hasBudget()) {
      try {
        const loadedFiles = await Promise.all(items.map(it =>
          loadLocalImageAsFile(it.path, it.name || getFilenameFromPath(it.path), it.asset?.src || "")
        ));
        if (loadedFiles.length === items.length && loadedFiles.every(Boolean)) {
          triedSyntheticDrop = true;
          const dropRes = tryUploadFilesViaSyntheticFlowDrop(loadedFiles);
          if (dropRes.ok) {
            anyDispatchedWithoutThrow = true;
            const waitMs = remainingBudget(4500);
            if (waitMs > 0 && await waitForFlowUploadSignal(beforeCount, beforeKeys, waitMs, items.length)) {
              console.log("[FlowUpload] ✅ 通道 1 (零菜单同步 DragEvent) 已确认 Flow 开始接收上传");
              return { ok: true, method: dropRes.method };
            }
            console.warn("[FlowUpload] ⚠️ 通道 1 (同步 DragEvent) 未检测到页面响应，自动切换下一上传通道...");
            errors.push("同步拖放未检测到页面响应");
          } else if (dropRes?.error) {
            errors.push(`同步拖放: ${dropRes.error}`);
          }
        } else {
          errors.push("本地图片字节读取不完整，改走原生通道");
        }
      } catch (e1) {
        errors.push(`通道 1 异常: ${String(e1?.message || e1)}`);
      }
    }

    // 通道 2（零菜单兜底）：安全坐标 CDP Input.dispatchDragEvent（仍不点击「+」菜单）
    if (!debuggerUnavailable && paths.length && hasBudget()) {
      try {
        setOverlayHiddenForUpload(true);
        try {
          if (document.querySelector(".cdk-overlay-pane:not(:empty)")) {
            document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
            await delay(120);
          }
          const pt = findFlowDropPoint();
          console.log(`[FlowUpload] 尝试通道 2 安全坐标原生拖放 (${paths.length} 张) @`, pt);
          const dragRes = await sendToExtension("nativeFileDrag", {
            paths,
            x: pt.x,
            y: pt.y,
            force: true
          });
          if (dragRes && dragRes.ok !== false && !dragRes.error) {
            anyDispatchedWithoutThrow = true;
            const waitMs = remainingBudget(5000);
            if (waitMs > 0 && await waitForFlowUploadSignal(beforeCount, beforeKeys, waitMs, items.length)) {
              console.log("[FlowUpload] ✅ 通道 2 (安全坐标原生拖放) 已确认 Flow 开始接收上传");
              return { ok: true, method: "native_file_drag" };
            }
            console.warn("[FlowUpload] ⚠️ 通道 2 (原生拖放) 未检测到页面响应，自动切换菜单文件控件兜底...");
          } else {
            if (dragRes?.code === "DEBUGGER_OCCUPIED" || dragRes?.code === "DEBUGGER_UNSUPPORTED") debuggerUnavailable = true;
            if (dragRes?.error) errors.push(`原生拖放: ${dragRes.error}`);
          }
        } finally {
          setOverlayHiddenForUpload(false);
        }
      } catch (e2) {
        errors.push(`通道 2 异常: ${String(e2?.message || e2)}`);
      }
    }

    // 通道 3（最后兜底）：Flow 顶部「添加媒体菜单 -> 上传」控件（CDP DOM.setFileInputFiles → 页面 File 字节注入）
    if (hasBudget()) {
      try {
        setOverlayHiddenForUpload(true);
        try {
          if (!debuggerUnavailable && paths.length) {
            const acquired = await acquireFlowPageFileInput();
            const { fileInput, cleanup } = acquired;
            try {
              if (fileInput) {
                let inpOk = false;
                if (fileInput.multiple || paths.length === 1) {
                  const res1 = await sendToExtension("nativeFileInputUpload", {
                    paths,
                    selector: `input[${FLOW_UPLOAD_INPUT_ATTR}='1']`,
                    force: !respectRegistry
                  });
                  if (res1 && res1.ok !== false && !res1.error) {
                    inpOk = true;
                  } else {
                    if (res1?.code === "DEBUGGER_OCCUPIED" || res1?.code === "DEBUGGER_UNSUPPORTED") debuggerUnavailable = true;
                    errors.push(`原生控件注入: ${res1?.error || "失败"}`);
                  }
                } else {
                  let allSingleOk = true;
                  for (let pi = 0; pi < paths.length; pi++) {
                    const p = paths[pi];
                    const subAcq = pi === 0 ? acquired : await acquireFlowPageFileInput();
                    if (!subAcq.fileInput) { allSingleOk = false; break; }
                    const resSingle = await sendToExtension("nativeFileInputUpload", {
                      paths: [p],
                      selector: `input[${FLOW_UPLOAD_INPUT_ATTR}='1']`,
                      force: !respectRegistry
                    });
                    if (pi > 0) await subAcq.cleanup();
                    if (!resSingle || resSingle.ok === false || resSingle.error) {
                      if (resSingle?.code === "DEBUGGER_OCCUPIED" || resSingle?.code === "DEBUGGER_UNSUPPORTED") debuggerUnavailable = true;
                      errors.push(`原生控件单张注入: ${resSingle?.error || "失败"}`);
                      allSingleOk = false;
                      break;
                    }
                    await delay(250);
                  }
                  inpOk = allSingleOk;
                }

                if (inpOk) {
                  anyDispatchedWithoutThrow = true;
                  // 保持菜单开启直到 Flow 完成文件读取并出现上传信号，避免提前关闭菜单触发 DestroyRef (_.TR Jf) 中断后续几张图片
                  const waitMs = remainingBudget(6500);
                  const gotSignal = waitMs > 0 && await waitForFlowUploadSignal(beforeCount, beforeKeys, waitMs, items.length);
                  await cleanup();
                  if (gotSignal) {
                    console.log("[FlowUpload] ✅ 通道 3a (菜单控件 + CDP DOM.setFileInputFiles) 已确认 Flow 开始接收上传");
                    return { ok: true, method: "native_file_input" };
                  }
                  console.warn("[FlowUpload] ⚠️ 通道 3a 执行后未检测到页面响应，尝试页面字节控件注入...");
                }
              }
            } finally {
              await cleanup();
            }
          }

          if (hasBudget()) {
            const fbRes = await tryUploadFilesViaPageInput(items, { allowSyntheticDropFallback: !triedSyntheticDrop });
            if (fbRes && fbRes.ok) {
              anyDispatchedWithoutThrow = true;
              const waitMs = remainingBudget(5500);
              if (waitMs > 0 && await waitForFlowUploadSignal(beforeCount, beforeKeys, waitMs, items.length)) {
                console.log(`[FlowUpload] ✅ 通道 3b (${fbRes.method}) 已确认 Flow 开始接收上传`);
                return { ok: true, method: fbRes.method };
              }
            } else if (fbRes?.error) {
              errors.push(`页面字节通道: ${fbRes.error}`);
            }
          }
        } finally {
          setOverlayHiddenForUpload(false);
        }
      } catch (e3) {
        errors.push(`通道 3 异常: ${String(e3?.message || e3)}`);
      }
    }

    if (anyDispatchedWithoutThrow) {
      return { ok: true, method: "dispatched_unconfirmed", warning: errors.join("；") };
    }
    return { ok: false, error: errors.join("；") || "所有上传通道均未成功" };
  }

  /**
   * 把缺失的本地图片批量上传到当前 Flow 项目，并等待素材出现在页面中。
   * @returns {Promise<{ok:boolean, uploaded:number, missing:string[], error?:string}>}
   */
  async function uploadLocalImagesToFlow({ rowFilter = null, silent = false, respectRegistry = true, requireRegistryForLocalPath = false } = {}) {
    if (uploadInFlight) { showToast("图片正在上传中，请稍候..."); return { ok: false, uploaded: 0, missing: [] }; }
    if (!location.href.includes("/project/")) {
      showToast("请先进入具体的 Flow 项目页面再上传图片", 5000);
      return { ok: false, uploaded: 0, missing: [], error: "未在 Flow 项目页面" };
    }
    const pending = getTasksNeedingUpload(rowFilter, { respectRegistry, requireRegistryForLocalPath });
    if (!pending.length) {
      if (!silent) showToast("所有任务图片都已在 Flow 中，无需上传");
      return { ok: true, uploaded: 0, missing: [] };
    }

    uploadInFlight = true;
    const needKeepAwake = !(typeof isVidsPage === "function" && isVidsPage()) && !(typeof state !== "undefined" && state?.isRunning) && !(typeof batchPromise !== "undefined" && batchPromise);
    if (needKeepAwake && typeof enableTabKeepAlive === "function") enableTabKeepAlive();
    const btn = document.getElementById("btn-upload-local");
    if (btn) btn.disabled = true;
    try {
      showToast(`📤 正在把 ${pending.length} 张本地图片上传到 Flow...`, 5000);
      scrollFlowGridToTop();

      const beforeImgs = getLoadedPageImages();
      const beforeKeys = snapshotImageKeys(beforeImgs);
      let droppedCount = 0;

      // 1) 分批级联上传（菜单原生控件 / 同步拖放 / 安全坐标原生拖放）
      for (let i = 0; i < pending.length; i += UPLOAD_BATCH_SIZE) {
        if (isStopRequested) break;
        const chunk = pending.slice(i, i + UPLOAD_BATCH_SIZE);
        const curImgs = getLoadedPageImages();
        const curKeys = snapshotImageKeys(curImgs);
        console.log(`[FlowUpload] 开始上传第 ${i / UPLOAD_BATCH_SIZE + 1} 批 ${chunk.length} 张:`, chunk.map(c => c.path));
        const res = await uploadChunkToFlowWithVerify(chunk, curImgs.length, curKeys, { respectRegistry });
        if (!res || !res.ok) {
          const combinedErr = res?.error || "未知错误";
          console.error("[FlowUpload] 图片上传彻底失败:", combinedErr);
          showToast(`❌ 图片上传失败：${combinedErr}`, 9000);
          return { ok: false, uploaded: 0, missing: pending.map(p => p.name), error: combinedErr };
        }
        droppedCount += chunk.length;
        registerUploads(chunk.map(c => c.path), { state: "pending", expect: beforeImgs.length + droppedCount });
        if (i + UPLOAD_BATCH_SIZE < pending.length) await delay(500);
      }

      // 2) 轮询 Flow 素材网格（以图片名字为主直接匹配页面图块，避免同名图被误判漏检）
      const start = Date.now();
      let remaining = pending;
      scrollFlowGridToTop();
      let latestPageImages = getLoadedPageImages();
      remaining = pending.filter(p => !findStrictPageImageForAsset(p.asset, p.fallbackPath, latestPageImages));
      while (remaining.length && Date.now() - start < UPLOAD_CONFIRM_TIMEOUT_MS) {
        if (isStopRequested) break;
        await delay(1200);
        scrollFlowGridToTop();
        latestPageImages = getLoadedPageImages();
        remaining = pending.filter(p => !findStrictPageImageForAsset(p.asset, p.fallbackPath, latestPageImages));
        if (remaining.length && mayHaveUnmountedOrUnnamedTiles(latestPageImages) && newTilesConfirmed(beforeKeys, beforeImgs.length, latestPageImages, droppedCount)) {
          console.log(`[FlowUpload] 无法按文件名确认 ${remaining.length} 张，但新出现的图块数 ≥ 拖放 ${droppedCount}，视为已全部到达`);
          remaining = [];
        }
        showToast(`📤 Flow 已接收 ${pending.length - remaining.length}/${pending.length} 张图片...`, 2200);
        if (!remaining.length) break;
      }
      // 给 Flow 一点时间完成缩略图/媒体处理
      if (!remaining.length) await delay(1500);

      // 3) 将任务的首帧与尾帧绑定到页面确认的图块，并记录 mediaKey 到登记表
      scrollFlowGridToTop();
      const pageImages = getLoadedPageImages();
      const freshImagesFinal = pageImages.filter(img => !beforeKeys.has(imageStableKey(img)));
      const remainingSet = new Set(remaining.map(r => r.path));
      pending.forEach(p => {
        if (remainingSet.has(p.path)) return;
        const matchedNew = findStrictPageImageForAsset(p.asset, p.fallbackPath, freshImagesFinal) ||
                           findStrictPageImageForAsset(p.asset, p.fallbackPath, pageImages);
        registerUploads([p.path], {
          state: "confirmed",
          mediaKey: matchedNew ? (matchedNew.primaryMediaKey || matchedNew.id || "") : ""
        });
      });

      state.tasks.forEach((task, idx) => {
        if (rowFilter !== null && idx !== rowFilter) return;
        const m = findStrictPageImageForAsset(task.image, task.local_image_path || "", freshImagesFinal) ||
                  findStrictPageImageForAsset(task.image, task.local_image_path || "", pageImages);
        if (m) {
          const authTarget = getAssetUploadName(task.image, task.local_image_path || "");
          task.image = {
            ...m,
            src: m.src,
            displayName: authTarget || task.image?.displayName || m.displayName,
            localImagePath: task.image?.localImagePath || task.local_image_path,
            targetName: task.image?.targetName || authTarget
          };
        }
        if (task.endImage || task.end_local_image_path) {
          const mEnd = findStrictPageImageForAsset(task.endImage, task.end_local_image_path || "", freshImagesFinal) ||
                       findStrictPageImageForAsset(task.endImage, task.end_local_image_path || "", pageImages);
          if (mEnd) {
            const authEndTarget = getAssetUploadName(task.endImage, task.end_local_image_path || "");
            task.endImage = {
              ...mEnd,
              src: mEnd.src,
              displayName: authEndTarget || task.endImage?.displayName || mEnd.displayName,
              localImagePath: task.endImage?.localImagePath || task.end_local_image_path,
              targetName: task.endImage?.targetName || authEndTarget
            };
          }
        }
        if (Array.isArray(task.referenceImages) && task.referenceImages.length) {
          task.referenceImages = task.referenceImages.map(refImg => {
            const rPath = refImg?.localImagePath || refImg?.path || "";
            const mRef = findStrictPageImageForAsset(refImg, rPath, freshImagesFinal) ||
                         findStrictPageImageForAsset(refImg, rPath, pageImages);
            if (!mRef) return refImg;
            const authRefTarget = getAssetUploadName(refImg, rPath);
            return {
              ...mRef,
              src: mRef.src || refImg?.src || "",
              displayName: authRefTarget || refImg?.displayName || mRef.displayName,
              localImagePath: rPath,
              path: rPath,
              targetName: refImg?.targetName || authRefTarget
            };
          });
          if (task.referenceImages[0]) {
            task.image = task.referenceImages[0];
          }
        }
      });
      await saveState();

      const missing = remaining.map(r => r.name);
      if (missing.length) {
        console.warn("[FlowUpload] 以下图片未在 Flow 中确认:", missing);
        showToast(`⚠️ 上传完成 ${pending.length - missing.length}/${pending.length}，未确认：${missing.slice(0, 3).join("、")}${missing.length > 3 ? " 等" : ""}`, 8000);
      } else {
        showToast(`✅ ${pending.length} 张本地图片已全部上传到 Flow`, 4000);
      }
      return { ok: missing.length === 0, uploaded: pending.length - missing.length, missing };
    } finally {
      if (needKeepAwake && !(typeof state !== "undefined" && state?.isRunning) && !(typeof batchPromise !== "undefined" && batchPromise) && typeof disableTabKeepAlive === "function") {
        disableTabKeepAlive();
      }
      setOverlayHiddenForUpload(false);
      uploadInFlight = false;
      if (btn) btn.disabled = false;
      try { renderTable(); } catch (_) {}
    }
  }

  /**
   * 全局托管模式：按「本地绝对路径列表」上传图片，并逐张确认是否真正进入 Flow。
   * 以图片名字为主：页面中已有同名图片时直接重新检测确认，绝不重复上传第二份。
   * @returns {Promise<{uploaded:string[], skipped:string[], failed:string[], errors:Object}>}
   */
  async function uploadPathsToFlow(paths, { timeoutMs = 60000 } = {}) {
    const clean = [...new Set((paths || []).map(p => String(p || "").trim()).filter(Boolean))];
    const result = { uploaded: [], skipped: [], failed: [], errors: {} };
    if (!clean.length) return result;
    const failAll = (list, reason) => list.forEach(p => { result.failed.push(p); result.errors[p] = reason; });

    if (!location.href.includes("/project/")) { failAll(clean, "浏览器当前不在 Flow 项目页面"); return result; }
    const overallDeadline = Date.now() + Math.max(10000, timeoutMs);
    for (let i = 0; uploadInFlight && i < 60; i++) await delay(500);
    if (uploadInFlight) { failAll(clean, "插件正在执行其他上传"); return result; }

    const nameOf = p => getFilenameFromPath(p);
    const findMatch = (p, imgs) => imgs.find(img => isExactAssetNameMatch(nameOf(p), img.displayName) || isStrictImageMatch(nameOf(p), img.displayName)) || null;

    uploadInFlight = true;
    const needKeepAwake = !(typeof isVidsPage === "function" && isVidsPage()) && !(typeof state !== "undefined" && state?.isRunning) && !(typeof batchPromise !== "undefined" && batchPromise);
    if (needKeepAwake && typeof enableTabKeepAlive === "function") enableTabKeepAlive();
    try {
      try { await ensureFlowAgentModeOff({ maxWaitMs: 4500, probeWaitMs: 600 }); } catch (_) {}
      scrollFlowGridToTop();
      await delay(220);
      let imgs = getLoadedPageImages();
      const regEntries = getProjectUploadEntries();
      const todo = [];
      result.verify = {};
      result.page_images_before = imgs.length;
      clean.forEach(p => {
        const matchedOnPage = findMatch(p, imgs);
        if (matchedOnPage) {
          console.log(`[FlowUpload] 托管上传：页面已存在同名图片 "${matchedOnPage.displayName}"，重新检测确认通过，跳过重复上传: ${p}`);
          result.skipped.push(p);
          result.verify[p] = "name";
          registerUploads([p], { state: "confirmed", mediaKey: matchedOnPage.primaryMediaKey || matchedOnPage.id || "" });
          return;
        }
        if (mayHaveUnmountedOrUnnamedTiles(imgs) && isRegisteredInFlow(p, imgs, regEntries)) {
          console.log(`[FlowUpload] 托管上传：登记表显示本浏览器已确认上传过本路径，跳过重复拖放: ${p}`);
          result.skipped.push(p);
          result.verify[p] = "registry";
          return;
        }
        todo.push(p);
      });
      if (!todo.length) return result;

      scrollFlowGridToTop();
      imgs = getLoadedPageImages();
      const beforeCount = imgs.length;
      const beforeKeys = snapshotImageKeys(imgs);
      const dispatched = [];
      for (let i = 0; i < todo.length; i += UPLOAD_BATCH_SIZE) {
        if (isStopRequested) break;
        if (Date.now() >= overallDeadline) {
          result.timed_out = true;
          failAll(todo.slice(i), "上传超时（超过 1 分钟上限）");
          break;
        }
        const chunk = todo.slice(i, i + UPLOAD_BATCH_SIZE);
        const curImgs = getLoadedPageImages();
        const curKeys = snapshotImageKeys(curImgs);
        const res = await uploadChunkToFlowWithVerify(chunk, curImgs.length, curKeys, { respectRegistry: true, deadlineMs: overallDeadline });
        if (!res || !res.ok) failAll(chunk, "上传失败：" + (res?.error || "未知错误"));
        else {
          dispatched.push(...chunk);
          registerUploads(chunk, { state: "pending" });
        }
        if (i + UPLOAD_BATCH_SIZE < todo.length) await delay(500);
      }

      // 轮询确认：以图片名字为主直接匹配页面图块，并严格控制总耗时不超过 deadline
      scrollFlowGridToTop();
      imgs = getLoadedPageImages();
      let waiting = dispatched.filter(p => !findMatch(p, imgs));
      let countConfirmed = false;
      while (waiting.length && Date.now() < overallDeadline) {
        if (isStopRequested) break;
        await delay(1000);
        scrollFlowGridToTop();
        imgs = getLoadedPageImages();
        waiting = waiting.filter(p => !findMatch(p, imgs));
        if (waiting.length && mayHaveUnmountedOrUnnamedTiles(imgs) && newTilesConfirmed(beforeKeys, beforeCount, imgs, dispatched.length)) {
          console.log(`[FlowUpload] 托管上传：新出现的图块 ≥ 拖放 ${dispatched.length}，视为已全部到达`);
          countConfirmed = true;
          break;
        }
      }
      const freshFinal = imgs.filter(img => !beforeKeys.has(imageStableKey(img)));
      dispatched.forEach(p => {
        if (!countConfirmed && waiting.includes(p)) {
          result.timed_out = true;
          result.failed.push(p);
          result.errors[p] = "Flow 页面中没有出现这张图片（上传超时）";
        } else {
          result.uploaded.push(p);
          result.verify[p] = waiting.includes(p) ? "count" : "name";
          const mNew = findMatch(p, freshFinal) || findMatch(p, imgs);
          registerUploads([p], { state: "confirmed", mediaKey: mNew ? (mNew.primaryMediaKey || mNew.id || "") : "" });
        }
      });
      result.page_images_after = imgs.length;
      if (result.uploaded.length) await delay(500);
      return result;
    } finally {
      if (needKeepAwake && !(typeof state !== "undefined" && state?.isRunning) && !(typeof batchPromise !== "undefined" && batchPromise) && typeof disableTabKeepAlive === "function") {
        disableTabKeepAlive();
      }
      setOverlayHiddenForUpload(false);
      uploadInFlight = false;
    }
  }

  // ----------------------------------------------------
  // 5. 对接导入解析与闭环报告导出
  // ----------------------------------------------------
  
  // 截取本地路径中的文件名
  function getFilenameFromPath(filePath) {
    if (!filePath) return "";
    const cleanPath = filePath.replace(/\\/g, "/");
    return cleanPath.substring(cleanPath.lastIndexOf("/") + 1);
  }

  function normalizeDuration(value, fallback = null) {
    if (value == null || value === "") return fallback;
    const match = String(value).trim().match(/^(\d+(?:\.\d+)?)\s*(?:s|秒|seconds?)?$/i);
    const seconds = match ? Number(match[1]) : NaN;
    if (!Number.isFinite(seconds) || seconds <= 0) throw new Error(`无效的视频秒数: ${value}`);
    return seconds;
  }

  // 手动解析 JSON 数据对接导入
  function handleJSONImport() {
    const rawVal = document.getElementById("flow-import-textarea").value.trim();
    if (!rawVal) {
      alert("内容为空！");
      return;
    }

    let parsedList = [];
    try {
      parsedList = JSON.parse(rawVal);
      if (!Array.isArray(parsedList)) {
        alert("导入数据格式错误！必须为 JSON 数组格式（由 [ 和 ] 包裹）。");
        return;
      }
    } catch (e) {
      alert(`JSON 解析失败，请检查格式！\n错误详情: ${e.message}`);
      return;
    }

    const hadNoPendingBefore = !state.tasks.some(t =>
      getTaskPromptEntries(t).length > 0 && (!Array.isArray(t.status) || t.status.some(s => s !== "success"))
    );
    let importCount = 0;
    try {
      importCount = importTaskList(parsedList);
    } catch (err) { alert(`导入失败：${err.message}`); return; }

    if (hadNoPendingBefore || (state.currentIndex || 0) >= state.tasks.length) {
      state.currentIndex = 0;
      state.currentLineIndex = 0;
    }

    closeImportDialog();
    renderTable();
    saveState();
    
    showToast(`导入成功！已加入 ${importCount} 个任务配置`);
  }

  // 可复用的任务导入核心（手动导入 / 全局托管模式共用）；出错时抛出异常，不弹窗
  function importTaskList(parsedList) {
    if (!Array.isArray(parsedList)) throw new Error("任务数据必须是数组");
    parsedList.forEach((item, index) => {
      if (!item || typeof item !== "object" || Array.isArray(item)) throw new Error(`第 ${index + 1} 项不是任务对象`);
      item.duration = normalizeDuration(item.duration ?? item.duration_seconds ?? item.durationSeconds, 6);
    });
    const loadedImages = getLoadedPageImages();
    console.log("[FlowUI] 正在导入 JSON，当前页面识别到的图片列表为:", loadedImages);
    
    let importCount = 0;
    const explicitResolutions = new Set();

    parsedList.forEach(item => {
      const prompt = item.prompt || item.text || "";
      const mode = item.mode || item.footageType || "VIDEO_FRAMES";
      const isExplicitFrameMode = String(item.mode || item.footageType || "").trim().toUpperCase() === "VIDEO_FRAMES";
      const duration = item.duration;
      const downloadPath = item.download_path || item.downloadPath || "";
      const firstFallbackImg = (!item.image_name && !item.imageName && !item.local_image_path && !item.localImagePath && Array.isArray(item.images) && item.images.length > 0)
        ? item.images[0]
        : null;
      const imageName = item.image_name || item.imageName || item.displayName || item.name
        || (typeof item.image === "string" ? item.image : "")
        || (typeof firstFallbackImg === "string" ? getFilenameFromPath(firstFallbackImg) : (firstFallbackImg?.name || firstFallbackImg?.displayName || firstFallbackImg?.image_name || ""))
        || "";
      const localImagePath = item.local_image_path || item.localImagePath || item.path
        || (typeof firstFallbackImg === "string" ? firstFallbackImg : (firstFallbackImg?.local_image_path || firstFallbackImg?.localImagePath || firstFallbackImg?.path || ""))
        || "";
      const hasAbsLocalPath = /^([a-zA-Z]:[\\/]|\/|\\\\)/.test(localImagePath);
      const localFileName = getFilenameFromPath(localImagePath);
      // 支持直接在 JSON 中传入网络图片或 Base64 DataURL
      const incomingSrc = item.image_data_url || item.imageDataUrl || item.image_url || item.imageUrl || item.src || item.image_src || item.base64 || item.image_base64 || item.dataUrl || "";

      // 多图参考数组（仅素材模式 VIDEO_REFERENCES 使用；首尾帧模式 VIDEO_FRAMES 严格仅传首帧，不解析多图参考数组）
      const regEntries = getProjectUploadEntries();
      const rawRefs = isExplicitFrameMode
        ? []
        : (Array.isArray(item.reference_images) ? item.reference_images : (Array.isArray(item.images) ? item.images : []));
      const parsedRefImages = [];
      rawRefs.forEach((rf, rIdx) => {
        const rNameRaw = typeof rf === "string"
          ? getFilenameFromPath(rf)
          : String(rf?.name || rf?.displayName || rf?.image_name || getFilenameFromPath(rf?.local_image_path || rf?.localImagePath || rf?.path || "") || "").trim();
        const rPath = typeof rf === "string"
          ? (/^([a-zA-Z]:[\\/]|\/|\\\\)/.test(rf) ? rf : "")
          : String(rf?.local_image_path || rf?.localImagePath || rf?.path || "").trim();
        const rSrc = (typeof rf === "object" && rf) ? (rf.src || rf.dataUrl || rf.image_data_url || "") : "";
        const rLocalName = getFilenameFromPath(rPath);
        if (!rNameRaw && !rPath && !rSrc) return;
        const matchedR = (rNameRaw || rLocalName) ? findPageImageMatchForSlot(loadedImages, rPath, rNameRaw) : null;
        const rDisplay = rNameRaw || rLocalName || (matchedR ? matchedR.displayName : `参考图_${rIdx + 1}`);
        const regRKey = matchedR
          ? getValidatedRegisteredMediaKey(rPath, loadedImages, regEntries)
          : getRegisteredMediaKey(rPath, regEntries);
        parsedRefImages.push(matchedR ? {
          ...matchedR,
          id: regRKey || matchedR.id,
          primaryMediaKey: regRKey || matchedR.primaryMediaKey,
          src: matchedR.src || rSrc,
          displayName: rDisplay,
          localImagePath: rPath,
          path: rPath,
          targetName: rNameRaw || rLocalName || ""
        } : {
          id: regRKey || null,
          primaryMediaKey: regRKey || null,
          displayName: rDisplay,
          src: rSrc,
          localImagePath: rPath,
          path: rPath,
          targetName: rNameRaw || rLocalName || ""
        });
      });

      // 尾帧图片字段（首尾帧模式）
      const endImageName = String(item.end_image_name || item.endImageName || "").trim();
      const endLocalImagePath = String(item.end_local_image_path || item.endLocalImagePath || "").trim();
      const hasAbsEndPath = /^([a-zA-Z]:[\\/]|\/|\\\\)/.test(endLocalImagePath);
      const endLocalFileName = getFilenameFromPath(endLocalImagePath);
      const endIncomingSrc = item.end_image_data_url || item.endImageDataUrl || item.end_image_url || item.endImageUrl || "";

      // 图片查找匹配逻辑：以图片名字为主，当前页面已检测到同名图片时直接精确/严格绑定；无本地路径时才允许模糊匹配
      const matchedImg = (imageName || localFileName)
        ? findPageImageMatchForSlot(loadedImages, localImagePath, imageName)
        : null;

      console.log("[FlowUI] 匹配比对详情:", {
        输入图名: imageName,
        输入本地路径: localImagePath,
        尾帧图名: endImageName || "(无)",
        匹配目标清理: { targetName: cleanCompactName(imageName), targetLocalName: cleanCompactName(localFileName) },
        匹配结果: matchedImg ? matchedImg.displayName : (hasAbsLocalPath ? "待校验/上传本地图片" : "未在页面即时找到")
      });

      const finalDisplayName = imageName || localFileName || (matchedImg ? matchedImg.displayName : "未命名素材");
      const regMediaKey = matchedImg
        ? getValidatedRegisteredMediaKey(localImagePath, loadedImages, regEntries)
        : getRegisteredMediaKey(localImagePath, regEntries);
      let finalTaskImage = null;

      if (matchedImg) {
        finalTaskImage = {
          ...matchedImg,
          id: regMediaKey || matchedImg.id,
          primaryMediaKey: regMediaKey || matchedImg.primaryMediaKey,
          src: matchedImg.src || incomingSrc,
          // 优先保留任务真实要求的原始文件名，严禁用模糊匹配到的页面其它图名覆盖！
          displayName: finalDisplayName,
          localImagePath: localImagePath,
          targetName: imageName || localFileName || ""
        };
      } else {
        finalTaskImage = {
          id: regMediaKey || null,
          primaryMediaKey: regMediaKey || null,
          displayName: finalDisplayName,
          src: incomingSrc,
          localImagePath: localImagePath,
          targetName: imageName || localFileName || ""
        };
      }

      // 尾帧素材匹配与构造（仅在显式提供了尾帧信息时生成，默认绝不自动分配）
      let finalTaskEndImage = null;
      if (endImageName || endLocalImagePath || endIncomingSrc) {
        const matchedEndImg = (endImageName || endLocalFileName)
          ? findPageImageMatchForSlot(loadedImages, endLocalImagePath, endImageName)
          : null;
        const finalEndDisplayName = endImageName || endLocalFileName || (matchedEndImg ? matchedEndImg.displayName : "尾帧素材");
        const regEndMediaKey = matchedEndImg
          ? getValidatedRegisteredMediaKey(endLocalImagePath, loadedImages, regEntries)
          : getRegisteredMediaKey(endLocalImagePath, regEntries);
        if (matchedEndImg) {
          finalTaskEndImage = {
            ...matchedEndImg,
            id: regEndMediaKey || matchedEndImg.id,
            primaryMediaKey: regEndMediaKey || matchedEndImg.primaryMediaKey,
            src: matchedEndImg.src || endIncomingSrc,
            displayName: finalEndDisplayName,
            localImagePath: endLocalImagePath,
            targetName: endImageName || endLocalFileName || ""
          };
        } else {
          finalTaskEndImage = {
            id: regEndMediaKey || null,
            primaryMediaKey: regEndMediaKey || null,
            displayName: finalEndDisplayName,
            src: endIncomingSrc,
            localImagePath: endLocalImagePath,
            targetName: endImageName || endLocalFileName || ""
          };
        }
      }

      // 语音配置（Google Flow 素材模式 VIDEO_REFERENCES 支持在添图后从「语音」标签搜索并添加语音）
      const voiceName = String(item.voice_name || item.voiceName || item.voice || "").trim();
      const voiceStyle = String(item.voice_style || item.voiceStyle || item.voice_performance || "").trim();

      // 只要存在尾帧，生成模式必须强制为 VIDEO_FRAMES（帧模式）；
      // 若指定了语音且未显式强制 VIDEO_FRAMES，自动使用 VIDEO_REFERENCES（素材模式）；
      // 若传入多张参考图则优先素材模式 VIDEO_REFERENCES
      const effectiveMode = finalTaskEndImage
        ? "VIDEO_FRAMES"
        : (voiceName && !isExplicitFrameMode
            ? "VIDEO_REFERENCES"
            : (parsedRefImages.length >= 2 && !item.mode && !item.footageType ? "VIDEO_REFERENCES" : mode));

      if ((!imageName && !localImagePath && !incomingSrc) && parsedRefImages.length > 0) {
        finalTaskImage = parsedRefImages[0];
      }
      // 严禁按换行符拆分多任务：一条任务始终只对应 1 个任务，不再因描述词/预设/运镜含换行符而裂变为多个任务
      const singlePromptFlag = true;

      // 关键！状态一律初始化为 pending 就绪态，绝不导入时判为 failed 错误！
      const linesCount = 1;
      const statusList = ["pending"];
      const messageList = ["等待批量调度"];

      // 提取 JSON 中可能指定的独立比例、分辨率、模型和间隔时间 (具备智能归一化与规则同步)
      const rawAspect = item.aspect_ratio || item.aspectRatio || "";
      let taskAspect = state.settings.aspectRatio;
      if (rawAspect.includes("9:16") || rawAspect.includes("9_16") || String(rawAspect).toUpperCase().includes("PORTRAIT")) {
        taskAspect = "ASPECT_RATIO_9_16";
      } else if (rawAspect.includes("1:1") || rawAspect.includes("1_1") || String(rawAspect).toUpperCase().includes("SQUARE")) {
        taskAspect = "ASPECT_RATIO_1_1";
      } else if (rawAspect.includes("16:9") || rawAspect.includes("16_9") || String(rawAspect).toUpperCase().includes("LANDSCAPE")) {
        taskAspect = "ASPECT_RATIO_16_9";
      }

      const rawRes = item.resolution || item.video_resolution || item._resolution_label || "";
      let taskRes = state.settings.resolution || "VIDEO_RESOLUTION_720P";
      if (String(rawRes).includes("360")) {
        taskRes = "VIDEO_RESOLUTION_360P";
        explicitResolutions.add(taskRes);
      } else if (String(rawRes).includes("1080")) {
        taskRes = "VIDEO_RESOLUTION_1080P";
        explicitResolutions.add(taskRes);
      } else if (String(rawRes).includes("720")) {
        taskRes = "VIDEO_RESOLUTION_720P";
        explicitResolutions.add(taskRes);
      }

      const rawModel = String(item.model || item.video_model || "").trim().toLowerCase();
      let taskModel = state.settings.videoModel || "omni_1_2_flash";
      if (rawModel) {
        if (
          rawModel.includes("omni") ||
          rawModel.includes("flash")
        ) {
          taskModel = "omni_1_2_flash";
        } else if (
          /low[\s\-_]*priority|lower[\s\-_]*priority|no[\s\-_]*watermark|低优先级|低優先|无水印|無水印/i.test(rawModel)
        ) {
          taskModel = "veo_3_1_lite_low_priority";
        } else if (rawModel.includes("quality")) {
          taskModel = "veo_3_1_quality";
        } else if (rawModel.includes("fast")) {
          taskModel = "veo_3_1_fast";
        } else if (rawModel.includes("lite") && (rawModel.includes("ultra") || rawModel.includes("5pt") || rawModel.includes("5积分"))) {
          taskModel = "veo_3_1_lite_ultra";
        } else if (rawModel.includes("lite")) {
          taskModel = "veo_3_1_lite";
        } else if (rawModel.includes("veo_2") || rawModel.includes("veo2") || rawModel === "veo 2") {
          taskModel = "veo_2";
        }
      }

      const rawInterval = item.interval ?? item.task_interval;
      let taskInterval = null;
      if (rawInterval !== undefined && rawInterval !== null && rawInterval !== "") {
        const parsedInt = Number(rawInterval);
        if (Number.isFinite(parsedInt) && parsedInt >= 0) {
          taskInterval = parsedInt;
          // 同步软件规则设置的间隔时间到全局设置，并将随机抖动归零以严格执行该间隔
          state.settings.interval = taskInterval;
          state.settings.intervalRandom = 0;
        }
      }

      const rawUseFixed = item.use_fixed_wait ?? item.useFixedWait;
      const rawFixedSec = item.fixed_wait_interval ?? item.fixedWaitInterval;
      let taskUseFixedWait = null;
      let taskFixedWaitSec = null;
      if (typeof rawUseFixed === "boolean") {
        taskUseFixedWait = rawUseFixed;
        state.settings.useFixedWait = rawUseFixed;
      }
      if (rawFixedSec !== undefined && rawFixedSec !== null && rawFixedSec !== "") {
        const parsedFw = Number(rawFixedSec);
        if (Number.isFinite(parsedFw) && parsedFw >= 1) {
          taskFixedWaitSec = Math.min(600, Math.round(parsedFw));
          state.settings.fixedWaitInterval = taskFixedWaitSec;
        }
      }

      // 同步软件规则设置的默认参数到插件面板
      if (rawAspect) state.settings.aspectRatio = taskAspect;
      if (rawModel) state.settings.videoModel = taskModel;
      if (finalTaskEndImage) state.settings.footageType = "VIDEO_FRAMES";
      else if (voiceName && !isExplicitFrameMode) state.settings.footageType = "VIDEO_REFERENCES";
      else if (item.mode || item.footageType) state.settings.footageType = mode;

      const rawMaxSub = Number(item.max_submit_attempts ?? item.maxSubmitAttempts);
      const maxSubmitAttempts = (Number.isFinite(rawMaxSub) && rawMaxSub >= 1) ? Math.floor(rawMaxSub) : 2;

      state.tasks.push({
        image: finalTaskImage,
        local_image_path: localImagePath || (parsedRefImages[0]?.localImagePath || ""),
        referenceImages: parsedRefImages,
        endImage: finalTaskEndImage,
        end_local_image_path: endLocalImagePath,
        voiceName: voiceName,
        voiceStyle: voiceStyle,
        text: prompt,
        single_prompt: singlePromptFlag,
        preset: "无模版(直接填入)",
        footageType: effectiveMode,
        count: item.count || 1,
        maxSubmitAttempts: maxSubmitAttempts,
        status: statusList,
        message: messageList,
        downloaded: new Array(linesCount).fill(false),
        download_path: downloadPath,
        duration: duration,
        aspectRatio: taskAspect,
        resolution: taskRes,
        videoModel: taskModel,
        interval: taskInterval,
        useFixedWait: taskUseFixedWait,
        fixedWaitInterval: taskFixedWaitSec,
        task_id: String(item.task_id || item.taskId || ""),
        target_video_path: String(item.target_video_path || item.targetVideoPath || ""),
        project_id: item.project_id || item.projectId || "",
        project_short: item.project_short || item.projectShort || "",
        segment_index: item.segment_index ?? item.segmentIndex ?? item.index ?? null,
        segment_no: item.segment_no || item.segmentNo || "",
        batch_no: item.batch_no ?? item.batchNo ?? null
      });
      importCount++;
    });

    // 若本次导入全部任务统一指定了同一个分辨率，同步更新全局设置下拉框（混合批次保持每行各自 resolution 独立）
    if (explicitResolutions.size === 1) {
      state.settings.resolution = Array.from(explicitResolutions)[0];
    }

    // 同步更新设置抽屉 DOM 控件显示
    const syncDomVal = (id, val) => {
      const el = document.getElementById(id);
      if (el && val !== undefined && val !== null) el.value = val;
    };
    syncDomVal("cfg-interval", state.settings.interval);
    syncDomVal("cfg-random", state.settings.intervalRandom);
    const fwChkSync = document.getElementById("cfg-use-fixed-wait");
    const fwInpSync = document.getElementById("cfg-fixed-wait");
    if (fwChkSync) fwChkSync.checked = !!state.settings.useFixedWait;
    if (fwInpSync) {
      fwInpSync.value = Math.max(1, Math.min(600, Number(state.settings.fixedWaitInterval) || 20));
      fwInpSync.disabled = !state.settings.useFixedWait;
    }
    syncDomVal("cfg-aspect", state.settings.aspectRatio);
    syncDomVal("cfg-resolution", state.settings.resolution);
    syncDomVal("cfg-model", state.settings.videoModel);
    syncDomVal("cfg-footagetype", state.settings.footageType);

    return importCount;
  }

  // 复制执行报告（供 Python 读取剪贴板，一键归位）
  function copyExecutionReport() {
    if (!state.tasks.length) {
      alert("当前任务列表为空，无可导出的报告。");
      return;
    }

    const report = state.tasks.map(task => {
      // 合并状态 (因为页面支持分行，导入只对应单条绝对路径，直接去 status[0])
      return {
        prompt: task.text,
        image_name: task.image?.displayName || "",
        end_image_name: task.endImage?.displayName || "",
        download_path: task.download_path,
        duration: task.duration ?? null,
        status: task.status[0] || "pending",
        message: task.message[0] || ""
      };
    });

    try {
      const jsonStr = JSON.stringify(report, null, 2);
      navigator.clipboard.writeText(jsonStr).then(() => {
        alert("执行报告 JSON 已成功复制到系统剪贴板！\n请回到您的 Python 客户端软件中读取并点击“剪切归位”按钮。");
      }).catch(err => {
        alert("复制剪贴板失败，请手动在控制台查看。");
        console.log("[Execution Report]", jsonStr);
      });
    } catch (e) {
      alert("导出错误: " + e.message);
    }
  }

  // ----------------------------------------------------
  // 6. 任务序号/项目简称解析、手动下载并重命名、任务表格渲染
  // ----------------------------------------------------
  function escapeHtmlAttr(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  // 解析任务所属项目简称 (01_用户名称前10字符) 与软件任务序号 (如 08 / 08.mp4)
  function parseTaskIdentity(task, rowIndex) {
    const dlPath = String(task?.download_path || "").trim();
    const imgPath = String(task?.image?.localImagePath || task?.local_image_path || "").trim();
    const normDl = dlPath.replace(/\\/g, "/");
    const normImg = imgPath.replace(/\\/g, "/");

    // 1. 提取项目文件夹完整名称 (如 01_用户的名称_备注-flow)
    let rawFolder = String(task?.project_id || "").trim();
    if (!rawFolder) {
      const pickFolderFromPath = (p) => {
        if (!p) return "";
        const parts = p.split("/").filter(Boolean);
        const flowFolder = parts.find(seg => /-flow$/i.test(seg));
        if (flowFolder) return flowFolder;
        const dlIdx = parts.findIndex(seg => seg.toLowerCase() === "downloads");
        if (dlIdx > 0) return parts[dlIdx - 1];
        if (parts.length >= 2) return parts[parts.length - 2];
        return "";
      };
      rawFolder = pickFolderFromPath(normDl) || pickFolderFromPath(normImg);
    }

    // 2. 提取「项目序号(01、02...) + 用户名称前10个字符」
    let projectShort = String(task?.project_short || "").trim();
    if (!projectShort && rawFolder) {
      const cleanFolder = rawFolder.replace(/-flow$/i, "").trim();
      const m = cleanFolder.match(/^(\d+)(?:[_\-\s]+(.*))?$/);
      if (m) {
        const numStr = m[1].padStart(2, "0");
        const rest = (m[2] || "").trim();
        let userNamePart = rest;
        const lastUnderscore = rest.lastIndexOf("_");
        if (lastUnderscore > 0) {
          userNamePart = rest.slice(0, lastUnderscore);
        }
        if (userNamePart.startsWith(`${numStr}_`)) {
          userNamePart = userNamePart.slice(numStr.length + 1).trim();
        }
        const first10 = Array.from(userNamePart).slice(0, 10).join("");
        projectShort = first10 ? `${numStr}_${first10}` : numStr;
      } else {
        projectShort = Array.from(cleanFolder).slice(0, 12).join("");
      }
    }
    if (!projectShort) {
      projectShort = "当前网页任务";
    }

    // 3. 提取软件中的具体任务序号 (如 01, 02, 08 -> 对应 08.mp4，与图片名称不同)
    let segmentNo = String(task?.segment_no || "").trim();
    let videoFileName = "";
    if (normDl) {
      const base = normDl.substring(normDl.lastIndexOf("/") + 1);
      if (base) {
        videoFileName = base;
        const stem = base.replace(/\.\w+$/, "");
        if (!segmentNo && stem) {
          segmentNo = /^\d+$/.test(stem) ? stem.padStart(2, "0") : stem;
        }
      }
    }
    if (!segmentNo && task?.segment_index != null && task.segment_index !== "") {
      const n = Number(task.segment_index);
      if (Number.isFinite(n) && n > 0) segmentNo = String(n).padStart(2, "0");
    }
    if (!segmentNo) {
      segmentNo = String(rowIndex + 1).padStart(2, "0");
    }
    if (!videoFileName) {
      videoFileName = `${segmentNo}.mp4`;
    }

    const batchNo = (task?.batch_no != null && task.batch_no !== "") ? Number(task.batch_no) : null;
    const saveDirPath = dlPath ? dlPath.replace(/[\\/][^\\/]+$/, "") : "";

    return {
      projectFull: rawFolder || projectShort,
      projectShort,
      segmentNo,
      videoFileName,
      batchNo: Number.isFinite(batchNo) && batchNo > 0 ? batchNo : null,
      fullSavePath: dlPath,
      saveDirPath
    };
  }

  // 浏览器端直接拉取视频 Blob 并触发重命名下载 (针对部分拦截 chrome.downloads 的特殊多开浏览器保底)
  async function triggerBrowserBlobRenameDownload(videoUrl, targetFileName, task, rowIndex, lineIdx = 0) {
    const cleanUrl = String(videoUrl || "").trim().replace(/&amp;/g, "&");
    if (!cleanUrl) return false;
    try {
      showToast(`⏳ 正在拉取视频数据并重命名为 ${targetFileName}...`, 4000);
      const resp = await fetch(cleanUrl, { credentials: "include" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const blobUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = blobUrl;
      a.download = targetFileName;
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      setTimeout(() => {
        try { a.remove(); URL.revokeObjectURL(blobUrl); } catch (_) {}
      }, 15000);
      if (task) {
        task.downloaded = task.downloaded || [];
        task.downloaded[lineIdx] = true;
        updateLineStatus(rowIndex, lineIdx, "success", `已手动下载并重命名: ${targetFileName}`);
      }
      showToast(`✅ 已通过浏览器直存下载并重命名为: ${targetFileName}\n📋 完整保存路径已复制到剪贴板`, 5000);
      return true;
    } catch (err) {
      console.warn("[FlowUI] Blob 拉取重命名失败，降级为 a[download] 直链触发:", err);
      try {
        const a = document.createElement("a");
        a.href = cleanUrl;
        a.download = targetFileName;
        a.target = "_blank";
        a.rel = "noopener";
        document.body.appendChild(a);
        a.click();
        a.remove();
        showToast(`⚠️ 已打开视频直链，请按 Ctrl+S 保存并粘贴剪贴板中的路径/文件名 (${targetFileName})`, 6000);
        return true;
      } catch (_) {
        return false;
      }
    }
  }

  // 执行手动下载并自动重命名 (优先走插件后台目录+重命名通道，失败自动降级为页面 Blob 重命名下载)
  async function executeManualDownloadAndRename(videoUrl, task, rowIndex, lineIdx = 0) {
    const cleanUrl = String(videoUrl || "").trim().replace(/&amp;/g, "&");
    if (!cleanUrl) {
      showToast("❌ 视频链接为空，无法下载");
      return false;
    }
    const identity = parseTaskIdentity(task, rowIndex);
    const targetRelPath = resolveDownloadPath(task?.download_path, { image: task?.image, rowIndex, lineIndex: lineIdx });
    const flatFileName = identity.videoFileName;
    const copyText = identity.fullSavePath || flatFileName;

    try {
      await navigator.clipboard.writeText(copyText);
    } catch (_) {}

    const mediaId = mediaIdFromVideoUrl(cleanUrl) || task?.mediaBindings?.[lineIdx]?.mediaIds?.[0] || "manual";
    console.log(`[FlowUI] 📥 手动下载并重命名启动: 项目=${identity.projectShort}, 序号=#${identity.segmentNo}, 目标=${targetRelPath}, URL=${cleanUrl.substring(0, 90)}`);

    const res = await sendToExtension("download", {
      url: cleanUrl,
      filename: targetRelPath,
      task: {
        manual: true,
        flatFilename: flatFileName,
        rowIndex,
        lineIndex: lineIdx,
        taskId: task?.taskId || `manual_${rowIndex}`,
        submissionId: task?.mediaBindings?.[lineIdx]?.submissionId || `manual_sub_${Date.now()}`,
        mediaId,
        projectId: getStorageKey(),
        download_path: targetRelPath
      }
    });

    if (res && res.success) {
      if (task) {
        task.videoUrls = task.videoUrls || [];
        task.videoUrls[lineIdx] = cleanUrl;
        task.downloadIds = task.downloadIds || [];
        task.downloadIds[lineIdx] = res.downloadId;
        task.downloaded = task.downloaded || [];
        task.downloaded[lineIdx] = true;
        updateLineStatus(rowIndex, lineIdx, "success", `已手动下载: ${identity.videoFileName}`);
      }
      showToast(
        `✅ 已手动下载并重命名: [${identity.projectShort}] #${identity.segmentNo} ➔ ${identity.videoFileName}\n📋 保存路径已复制到剪贴板`,
        4500
      );
      return true;
    }

    console.warn("[FlowUI] 后台扩展下载返回失败，启动页面级 Blob 重命名保底下载:", res?.error);
    return await triggerBrowserBlobRenameDownload(cleanUrl, flatFileName, task, rowIndex, lineIdx);
  }

  // 自动查找当前任务行在页面或缓存中对应的视频候选列表
  async function findTaskVideoCandidates(task, lineIdx = 0) {
    const candidates = [];
    const seenUrls = new Set();
    const addCandidate = (url, thumbSrc = "", promptText = "", source = "") => {
      const clean = String(url || "").trim().replace(/&amp;/g, "&");
      if (!clean || isStaticShowcaseAsset(clean)) return;
      const key = videoIdentity(clean);
      if (seenUrls.has(key)) return;
      seenUrls.add(key);
      candidates.push({ url: clean, mediaId: mediaIdFromVideoUrl(clean), thumbSrc, promptText, source });
    };

    // 1. 已记录在 task.videoUrls 中的直链
    if (task?.videoUrls?.[lineIdx]) {
      addCandidate(task.videoUrls[lineIdx], "", task.text || "", "任务已缓存直链");
    }

    // 2. 已记录在 mediaBindings 或全局拦截表中的直链
    const binding = task?.mediaBindings?.[lineIdx];
    const boundIds = [
      ...(Array.isArray(binding?.readyIds) ? binding.readyIds : []),
      ...(Array.isArray(binding?.mediaIds) ? binding.mediaIds : [])
    ];
    for (const mId of boundIds) {
      if (binding?.urls?.[mId]) addCandidate(binding.urls[mId], "", task.text || "", `绑定ID (${mId.slice(0, 8)})`);
      if (discoveredVideoUrlsById.has(mId)) addCandidate(discoveredVideoUrlsById.get(mId), "", task.text || "", `网络拦截ID (${mId.slice(0, 8)})`);
    }

    // 3. 根据任务独有提示词或 mediaId 在当前页面定位所属批次容器，并自动唤醒懒加载 <video>
    const container = findCurrentBatchContainer(task, lineIdx);
    if (container) {
      const tiles = Array.from(container.querySelectorAll("flow-video-tile"));
      if (tiles.length > 0) {
        tiles.forEach(t => triggerTileHover(t));
        await delay(380);
      }
      const promptEl = container.querySelector(".prompt-text, flow-expandable-prompt");
      const containerPrompt = promptEl ? (promptEl.innerText || promptEl.textContent || "").trim() : (task?.text || "");
      const videos = Array.from(container.querySelectorAll("video"));
      for (const v of videos) {
        const src = (v.getAttribute("src") || v.currentSrc || v.src || "").trim().replace(/&amp;/g, "&");
        const tile = typeof v.closest === "function" ? (v.closest("flow-video-tile") || v.closest("flow-grid-tile-container")) : null;
        const thumbImg = tile ? tile.querySelector("img.thumbnail, img[src*='flow.google.com/asb/'], img[src*='flow-content.google/image/']") : null;
        const thumbSrc = thumbImg ? (thumbImg.getAttribute("src") || thumbImg.src || "") : "";
        if (src) addCandidate(src, thumbSrc, containerPrompt, "页面提示词精准匹配");
      }
    }

    return candidates;
  }

  // 打开可视化「手动选择页面视频并重命名下载」弹窗
  async function openManualDownloadPickerModal(task, rowIndex, lineIdx = 0, preloadedCandidates = null) {
    const existingModal = document.getElementById("flow-manual-dl-modal");
    if (existingModal) existingModal.remove();

    const identity = parseTaskIdentity(task, rowIndex);
    const autoList = Array.isArray(preloadedCandidates) ? preloadedCandidates : await findTaskVideoCandidates(task, lineIdx);

    // 扫描页面上所有批次容器中的视频卡片，先唤醒可见区域的缩略图懒加载
    const allTiles = Array.from(document.querySelectorAll("flow-video-tile"));
    for (const tile of allTiles.slice(0, 12)) {
      const v = tile.querySelector("video");
      const hasSrc = v && (v.getAttribute("src") || v.currentSrc || v.src);
      if (!hasSrc) triggerTileHover(tile);
    }
    if (allTiles.length > 0) await delay(380);

    const pageVideos = [];
    const seenKeys = new Set();
    const autoKeys = new Set(autoList.map(c => videoIdentity(c.url)));

    // 先加入自动匹配的候选视频
    for (const item of autoList) {
      const k = videoIdentity(item.url);
      seenKeys.add(k);
      pageVideos.push({ ...item, isMatched: true });
    }

    // 再扫描页面上所有 video 元素
    const allVideoEls = Array.from(document.querySelectorAll("flow-video-tile video, .batch-container video, .virtual-item-container video, video"));
    for (const v of allVideoEls) {
      if (v.closest && v.closest("#flow-batch-overlay")) continue;
      const src = (v.getAttribute("src") || v.currentSrc || v.src || "").trim().replace(/&amp;/g, "&");
      if (!src || isStaticShowcaseAsset(src)) continue;
      const k = videoIdentity(src);
      if (seenKeys.has(k)) continue;
      seenKeys.add(k);

      const tile = typeof v.closest === "function" ? (v.closest("flow-video-tile") || v.closest("flow-grid-tile-container")) : null;
      const thumbImg = tile ? tile.querySelector("img.thumbnail, img[src*='flow.google.com/asb/'], img[src*='flow-content.google/image/']") : null;
      const thumbSrc = thumbImg ? (thumbImg.getAttribute("src") || thumbImg.src || "") : "";
      const batchContainer = typeof v.closest === "function" ? v.closest(".batch-container, .virtual-item-container") : null;
      const promptEl = batchContainer ? batchContainer.querySelector(".prompt-text, flow-expandable-prompt") : null;
      const promptText = promptEl ? (promptEl.innerText || promptEl.textContent || "").trim() : "";

      pageVideos.push({
        url: src,
        mediaId: mediaIdFromVideoUrl(src),
        thumbSrc,
        promptText,
        source: "当前页面视频",
        isMatched: autoKeys.has(k)
      });
    }

    const modal = document.createElement("div");
    modal.id = "flow-manual-dl-modal";
    modal.style.cssText = "position:fixed; inset:0; z-index:2147483646; background:rgba(9,13,22,0.78); backdrop-filter:blur(6px); display:flex; align-items:center; justify-content:center; padding:20px; font-family:var(--flow-font-body, system-ui, sans-serif);";

    const relPathDisplay = resolveDownloadPath(task?.download_path, { image: task?.image, rowIndex, lineIndex: lineIdx, projectName: task?.project_name || identity.projectFull });
    const fullPathDisplay = `<浏览器默认下载路径>/${relPathDisplay}`;
    const cardsHtml = pageVideos.length > 0 ? pageVideos.map((item, idx) => `
      <div style="display:flex; align-items:center; gap:12px; padding:10px 12px; border-radius:8px; background:${item.isMatched ? 'rgba(16,185,129,0.14)' : 'rgba(30,41,59,0.75)'}; border:1px solid ${item.isMatched ? '#10b981' : 'rgba(148,163,184,0.22)'};">
        <div style="width:64px; height:84px; border-radius:6px; overflow:hidden; background:#0f172a; flex-shrink:0; display:flex; align-items:center; justify-content:center; border:1px solid rgba(255,255,255,0.1);">
          ${item.thumbSrc
            ? `<img src="${escapeHtmlAttr(item.thumbSrc)}" style="width:100%; height:100%; object-fit:cover;" />`
            : `<video src="${escapeHtmlAttr(item.url)}" muted preload="metadata" style="width:100%; height:100%; object-fit:cover;"></video>`}
        </div>
        <div style="flex:1; min-width:0; display:flex; flex-direction:column; gap:5px;">
          <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
            ${item.isMatched
              ? `<span style="background:#10b981; color:#fff; font-size:11px; font-weight:700; padding:2px 7px; border-radius:4px;">🎯 自动匹配本任务 (#${escapeHtmlAttr(identity.segmentNo)})</span>`
              : `<span style="background:rgba(148,163,184,0.2); color:#cbd5e1; font-size:11px; padding:2px 7px; border-radius:4px;">页面视频 #${idx + 1}</span>`}
            <span style="color:#94a3b8; font-size:11px;">${escapeHtmlAttr(item.source || "")}</span>
          </div>
          <div style="color:#e2e8f0; font-size:12px; line-height:1.4; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden;" title="${escapeHtmlAttr(item.promptText || "")}">
            ${escapeHtmlAttr(item.promptText || "(未提取到卡片提示词文本)")}
          </div>
        </div>
        <div style="display:flex; flex-direction:column; gap:6px; flex-shrink:0;">
          <button class="btn-modal-ext-dl" data-idx="${idx}" style="padding:6px 12px; border-radius:6px; border:none; background:#8b5cf6; color:#fff; font-size:12px; font-weight:600; cursor:pointer; white-space:nowrap;">
            📥 下载并重命名为 ${escapeHtmlAttr(identity.videoFileName)}
          </button>
          <button class="btn-modal-blob-dl" data-idx="${idx}" style="padding:5px 10px; border-radius:6px; border:1px solid rgba(56,189,248,0.45); background:rgba(56,189,248,0.12); color:#38bdf8; font-size:11px; font-weight:600; cursor:pointer; white-space:nowrap;" title="若插件后台下载被浏览器拦截，点击此按钮直接用网页流式下载为 ${escapeHtmlAttr(identity.videoFileName)}">
            💾 浏览器直存 ${escapeHtmlAttr(identity.videoFileName)}
          </button>
        </div>
      </div>
    `).join("") : `
      <div style="text-align:center; padding:32px 16px; color:#94a3b8; font-size:13px;">
        当前页面暂未检测到已加载出视频直链的卡片。<br/>
        请先关闭此窗口，将鼠标移动到网页上已生成的视频缩略图上悬停 1 秒，再点击「📥 手动下载」。
      </div>
    `;

    setSafeHTML(modal, `
      <div style="width:740px; max-width:95vw; max-height:86vh; background:#0f172a; border:1px solid rgba(139,92,246,0.45); border-radius:12px; box-shadow:0 24px 60px rgba(0,0,0,0.65); display:flex; flex-direction:column; overflow:hidden; color:#f8fafc;">
        <div style="padding:14px 18px; background:rgba(30,41,59,0.9); border-bottom:1px solid rgba(148,163,184,0.18); display:flex; align-items:center; justify-content:space-between;">
          <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
            <span style="font-size:15px; font-weight:700; color:#f8fafc;">📥 手动下载并重命名</span>
            <span style="background:rgba(139,92,246,0.22); border:1px solid rgba(139,92,246,0.5); color:#c4b5fd; font-size:12px; font-weight:700; padding:2px 8px; border-radius:5px;">
              项目: ${escapeHtmlAttr(identity.projectShort)}
            </span>
            <span style="background:rgba(16,185,129,0.2); border:1px solid rgba(16,185,129,0.5); color:#6ee7b7; font-size:12px; font-weight:700; padding:2px 8px; border-radius:5px;">
              任务序号: #${escapeHtmlAttr(identity.segmentNo)} (${escapeHtmlAttr(identity.videoFileName)})${identity.batchNo ? ` · 第${identity.batchNo}批` : ""}
            </span>
          </div>
          <button id="btn-close-manual-dl-modal" style="background:transparent; border:none; color:#94a3b8; font-size:18px; cursor:pointer; padding:2px 6px;">✕</button>
        </div>

        <div style="padding:12px 18px; background:rgba(15,23,42,0.95); border-bottom:1px solid rgba(148,163,184,0.14); display:flex; flex-direction:column; gap:8px; font-size:12px;">
          <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap;">
            <div style="color:#cbd5e1; min-width:0; flex:1; word-break:break-all;">
              <strong style="color:#94a3b8;">软件目标保存位置：</strong>
              <code style="color:#38bdf8; background:rgba(30,41,59,0.9); padding:2px 6px; border-radius:4px;">${escapeHtmlAttr(fullPathDisplay)}</code>
            </div>
            <div style="display:flex; gap:6px; flex-shrink:0;">
              <button id="btn-copy-full-save-path" style="padding:4px 9px; border-radius:5px; border:1px solid rgba(148,163,184,0.3); background:rgba(51,65,85,0.8); color:#e2e8f0; font-size:11px; cursor:pointer;">📋 复制完整保存路径</button>
              <button id="btn-copy-only-filename" style="padding:4px 9px; border-radius:5px; border:1px solid rgba(148,163,184,0.3); background:rgba(51,65,85,0.8); color:#e2e8f0; font-size:11px; cursor:pointer;">📋 仅复制 ${escapeHtmlAttr(identity.videoFileName)}</button>
            </div>
          </div>
          <div style="color:#94a3b8; font-size:11px;">
            💡 提示：点击下方按钮会自动将视频下载并重命名为 <strong style="color:#f8fafc;">${escapeHtmlAttr(identity.videoFileName)}</strong>。若浏览器弹出“另存为”窗口，可直接按 <strong style="color:#f8fafc;">Ctrl+V</strong> 粘贴上方已为您复制好的完整路径！
          </div>
        </div>

        <div style="padding:14px 18px; overflow-y:auto; display:flex; flex-direction:column; gap:10px; max-height:58vh;">
          ${cardsHtml}
        </div>
      </div>
    `);

    document.body.appendChild(modal);

    const closeBtn = modal.querySelector("#btn-close-manual-dl-modal");
    if (closeBtn) closeBtn.addEventListener("click", () => modal.remove());
    modal.addEventListener("click", (e) => {
      if (e.target === modal) modal.remove();
    });

    const copyPathBtn = modal.querySelector("#btn-copy-full-save-path");
    if (copyPathBtn) {
      copyPathBtn.addEventListener("click", () => {
        navigator.clipboard.writeText(fullPathDisplay).then(() => {
          showToast(`✅ 已复制完整保存路径: ${fullPathDisplay}`);
        }).catch(() => {});
      });
    }
    const copyNameBtn = modal.querySelector("#btn-copy-only-filename");
    if (copyNameBtn) {
      copyNameBtn.addEventListener("click", () => {
        navigator.clipboard.writeText(identity.videoFileName).then(() => {
          showToast(`✅ 已复制目标文件名: ${identity.videoFileName}`);
        }).catch(() => {});
      });
    }

    modal.querySelectorAll(".btn-modal-ext-dl").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        const idx = parseInt(e.currentTarget.dataset.idx, 10);
        const targetItem = pageVideos[idx];
        if (!targetItem) return;
        await executeManualDownloadAndRename(targetItem.url, task, rowIndex, lineIdx);
        modal.remove();
      });
    });

    modal.querySelectorAll(".btn-modal-blob-dl").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        const idx = parseInt(e.currentTarget.dataset.idx, 10);
        const targetItem = pageVideos[idx];
        if (!targetItem) return;
        try { await navigator.clipboard.writeText(fullPathDisplay); } catch (_) {}
        await triggerBrowserBlobRenameDownload(targetItem.url, identity.videoFileName, task, rowIndex, lineIdx);
        modal.remove();
      });
    });
  }

  // 点击任务行「📥 手动下载」按钮的主入口
  async function handleManualDownloadForTask(task, rowIndex, lineIdx = 0, forcePicker = false) {
    const identity = parseTaskIdentity(task, rowIndex);
    const copyText = identity.fullSavePath || identity.videoFileName;
    try {
      await navigator.clipboard.writeText(copyText);
    } catch (_) {}

    const candidates = await findTaskVideoCandidates(task, lineIdx);
    // 如果精准找到了唯一匹配的本任务视频且未要求强制打开选择器，直接一键下载并重命名！
    if (!forcePicker && candidates.length === 1 && !task?.downloaded?.[lineIdx]) {
      const ok = await executeManualDownloadAndRename(candidates[0].url, task, rowIndex, lineIdx);
      if (ok) return;
    }
    // 若未自动匹配到唯一视频、或已下载过想重新选择、或按住 Shift 点击，则打开可视化页面视频选择与重命名弹窗
    await openManualDownloadPickerModal(task, rowIndex, lineIdx, candidates);
  }

  function renderTable() {
    const tbody = document.querySelector("#flow-tasks-table tbody");
    if (!tbody) return;
    tbody.replaceChildren();

    // 自动对任务列表中没有预览图的任务（含首帧与尾帧）以文件名优先结合页面图片进行关联补全
    const pageImages = getLoadedPageImages();
    if (pageImages.length > 0) {
      const regEntries = getProjectUploadEntries();
      state.tasks.forEach(task => {
        if (!task.image?.src) {
          const localPath = task.image?.localImagePath || task.local_image_path || "";
          const taskName = task.image?.targetName || task.image?.displayName || "";
          const localName = getFilenameFromPath(localPath);
          const matched = findPageImageMatchForSlot(pageImages, localPath, taskName);
          if (matched) {
            const validRegKey = getValidatedRegisteredMediaKey(localPath, pageImages, regEntries);
            task.image = {
              ...matched,
              id: validRegKey || matched.id,
              primaryMediaKey: validRegKey || matched.primaryMediaKey,
              src: matched.src,
              displayName: localName || task.image?.displayName || matched.displayName,
              localImagePath: localPath,
              targetName: task.image?.targetName || localName || taskName || ""
            };
          }
        }
        if (task.endImage && !task.endImage.src) {
          const endLocalPath = task.endImage.localImagePath || task.end_local_image_path || "";
          const endName = task.endImage.targetName || task.endImage.displayName || "";
          const endLocalName = getFilenameFromPath(endLocalPath);
          const matchedEnd = findPageImageMatchForSlot(pageImages, endLocalPath, endName);
          if (matchedEnd) {
            const validRegEndKey = getValidatedRegisteredMediaKey(endLocalPath, pageImages, regEntries);
            task.endImage = {
              ...matchedEnd,
              id: validRegEndKey || matchedEnd.id,
              primaryMediaKey: validRegEndKey || matchedEnd.primaryMediaKey,
              src: matchedEnd.src,
              displayName: endLocalName || task.endImage.displayName || matchedEnd.displayName,
              localImagePath: endLocalPath,
              targetName: task.endImage.targetName || endLocalName || endName || ""
            };
          }
        }
      });
    }

    if (!state.tasks.length) {
      setSafeHTML(tbody, `
        <tr>
          <td colspan="9" style="text-align: center; color: var(--flow-text-secondary); padding: 40px 0;">
            暂无任务。请点击“导入外部 JSON”粘贴任务数据，或点击“加载页面图片”直接导入当前网页上的原料。
          </td>
        </tr>
      `);
      return;
    }

    state.tasks.forEach((task, rowIndex) => {
      const tr = document.createElement("tr");
      const identity = parseTaskIdentity(task, rowIndex);

      // 0. 任务序号 / 所属项目简称列 (显示 01_用户名称前10字符 + 软件中的具体任务序号如 #08 / 08.mp4)
      const seqTd = document.createElement("td");
      seqTd.style.textAlign = "center";
      seqTd.style.verticalAlign = "middle";
      const fullTooltip = `所属项目: ${identity.projectFull}\n软件任务序号: #${identity.segmentNo} (${identity.videoFileName})${identity.batchNo ? `\n所属批次: 第 ${identity.batchNo} 批` : ""}\n首帧图片: ${task.image?.displayName || "无"}${task.endImage ? `\n尾帧图片: ${task.endImage.displayName || "无"}` : ""}\n保存位置: ${identity.fullSavePath || "默认下载目录"}\n(点击可复制完整保存路径)`;
      setSafeHTML(seqTd, `
        <div class="cell-seq-project-box" title="${escapeHtmlAttr(fullTooltip)}" style="display:flex; flex-direction:column; align-items:center; gap:3px; padding:2px 1px; cursor:pointer; user-select:none;">
          <div style="display:flex; align-items:center; justify-content:center; gap:3px; flex-wrap:wrap;">
            <span style="background:linear-gradient(135deg, #8b5cf6, #6366f1); color:#fff; font-weight:800; font-size:10px; padding:1px 5px; border-radius:4px; box-shadow:0 2px 5px rgba(139,92,246,0.3);">
              #${escapeHtmlAttr(identity.segmentNo)}
            </span>
            ${identity.batchNo ? `<span style="background:rgba(56,189,248,0.16); border:1px solid rgba(56,189,248,0.4); color:#38bdf8; font-size:9px; font-weight:700; padding:1px 4px; border-radius:3px;">批${identity.batchNo}</span>` : ""}
          </div>
          <div style="font-size:10px; font-weight:600; color:#e2e8f0; max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtmlAttr(identity.projectFull)}">
            ${escapeHtmlAttr(identity.projectShort)}
          </div>
          <div style="font-size:9px; color:#94a3b8; background:rgba(30,41,59,0.75); border:1px solid rgba(148,163,184,0.2); padding:1px 4px; border-radius:3px; max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
            ${escapeHtmlAttr(identity.videoFileName)}
          </div>
        </div>
      `);
      const seqBox = seqTd.querySelector(".cell-seq-project-box");
      if (seqBox) {
        seqBox.addEventListener("click", (e) => {
          e.stopPropagation();
          const copyTarget = identity.fullSavePath || identity.videoFileName;
          navigator.clipboard.writeText(copyTarget).then(() => {
            showToast(`📋 已复制 [${identity.projectShort} #${identity.segmentNo}] 保存路径:\n${copyTarget}`, 3500);
          }).catch(() => {});
        });
      }
      tr.appendChild(seqTd);
      
      // 1. 图片预览与名称展示列（支持单图 & 首尾帧上下双槽展示）
      const imgTd = document.createElement("td");
      imgTd.style.textAlign = "center";
      
      const imgPreviewSrc = task.image?.src || (task.image?.primaryMediaKey?.startsWith("http") ? task.image.primaryMediaKey : "");
      const taskDisplayName = task.image?.displayName || "未命名素材";
      const hasEndSlot = !!(task.endImage && (task.endImage.displayName || task.endImage.src || task.endImage.localImagePath));
      const endPreviewSrc = hasEndSlot
        ? (task.endImage.src || (task.endImage.primaryMediaKey?.startsWith("http") ? task.endImage.primaryMediaKey : ""))
        : "";
      const endDisplayName = hasEndSlot ? (task.endImage.displayName || getFilenameFromPath(task.endImage.localImagePath || "") || "尾帧素材") : "";

      const pickLocalImageForSlot = (slotRole) => {
        const fileInput = document.createElement("input");
        fileInput.type = "file";
        fileInput.accept = "image/*";
        fileInput.style.setProperty("display", "none", "important");
        fileInput.onchange = (e) => {
          const file = e.target.files[0];
          if (file) {
            const reader = new FileReader();
            reader.onload = (loadEvt) => {
              if (slotRole === "end") {
                if (!task.endImage) task.endImage = {};
                task.endImage.src = loadEvt.target.result;
                task.endImage.displayName = file.name;
                task.endImage.targetName = file.name;
                task.footageType = "VIDEO_FRAMES";
              } else {
                if (!task.image) task.image = {};
                task.image.src = loadEvt.target.result;
                if (!task.image.displayName || task.image.displayName === "未命名素材" || task.image.displayName.startsWith("素材图片_")) {
                  task.image.displayName = file.name;
                }
              }
              saveState();
              renderTable();
              showToast(`已成功为${slotRole === "end" ? "尾帧" : "首帧"}加载图片: ${file.name}`);
            };
            reader.readAsDataURL(file);
          }
        };
        document.body.appendChild(fileInput);
        fileInput.click();
        fileInput.remove();
      };

      if (hasEndSlot) {
        setSafeHTML(imgTd, `
          <div style="display:flex; flex-direction:column; gap:5px; align-items:stretch; padding:2px;">
            <div class="cell-image-container slot-start" title="首帧: ${escapeHtmlAttr(taskDisplayName)}（点击可更换本地预览）" data-row="${rowIndex}" style="display:flex; align-items:center; gap:5px; padding:3px 5px; border-radius:6px; background:rgba(37,99,235,0.14); border:1px solid rgba(59,130,246,0.38); cursor:pointer;">
              ${imgPreviewSrc
                ? `<img src="${escapeHtmlAttr(imgPreviewSrc)}" alt="首帧" style="width:28px; height:28px; object-fit:cover; border-radius:4px; flex-shrink:0;" />`
                : `<div style="width:28px; height:28px; border-radius:4px; background:rgba(15,23,42,0.6); display:flex; align-items:center; justify-content:center; font-size:11px; flex-shrink:0;">📸</div>`}
              <div style="min-width:0; text-align:left; flex:1;">
                <div style="font-size:9px; font-weight:700; color:#60a5fa; line-height:1.1;">首帧</div>
                <div style="font-size:10px; color:#e2e8f0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtmlAttr(taskDisplayName)}">${escapeHtmlAttr(taskDisplayName)}</div>
              </div>
            </div>
            <div class="cell-image-container slot-end" title="尾帧: ${escapeHtmlAttr(endDisplayName)}（点击可更换本地预览）" data-row="${rowIndex}" style="display:flex; align-items:center; gap:5px; padding:3px 5px; border-radius:6px; background:rgba(124,58,237,0.16); border:1px solid rgba(167,139,250,0.42); cursor:pointer;">
              ${endPreviewSrc
                ? `<img src="${escapeHtmlAttr(endPreviewSrc)}" alt="尾帧" style="width:28px; height:28px; object-fit:cover; border-radius:4px; flex-shrink:0;" />`
                : `<div style="width:28px; height:28px; border-radius:4px; background:rgba(15,23,42,0.6); display:flex; align-items:center; justify-content:center; font-size:11px; flex-shrink:0;">🎬</div>`}
              <div style="min-width:0; text-align:left; flex:1;">
                <div style="font-size:9px; font-weight:700; color:#c4b5fd; line-height:1.1;">尾帧</div>
                <div style="font-size:10px; color:#e2e8f0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtmlAttr(endDisplayName)}">${escapeHtmlAttr(endDisplayName)}</div>
              </div>
            </div>
          </div>
        `);
        const startSlotEl = imgTd.querySelector(".slot-start");
        const endSlotEl = imgTd.querySelector(".slot-end");
        if (startSlotEl) startSlotEl.addEventListener("click", () => pickLocalImageForSlot("start"));
        if (endSlotEl) endSlotEl.addEventListener("click", () => pickLocalImageForSlot("end"));
      } else if (Array.isArray(task.referenceImages) && task.referenceImages.length > 1) {
        const refCnt = task.referenceImages.length;
        const refNamesTitle = task.referenceImages.map((rf, i) => `#${i + 1} ${rf.displayName || rf.targetName || getFilenameFromPath(rf.localImagePath || "")}`).join("\n");
        setSafeHTML(imgTd, `
          <div class="cell-image-container" title="${escapeHtmlAttr(refNamesTitle)}" data-row="${rowIndex}">
            <div class="cell-image-box ${imgPreviewSrc ? "has-image" : "no-image"}">
              ${imgPreviewSrc
                ? `<img class="cell-image-preview" src="${escapeHtmlAttr(imgPreviewSrc)}" alt="参考图" />`
                : `<span style="font-size:16px;">🖼️</span>`}
              <span style="position:absolute; right:3px; bottom:3px; background:rgba(13,148,136,0.92); color:#fff; font-size:10px; font-weight:700; padding:1px 5px; border-radius:999px;">×${refCnt}</span>
            </div>
            <span class="cell-image-name" title="${escapeHtmlAttr(refNamesTitle)}">参考图 ×${refCnt}</span>
          </div>
        `);
      } else {
        if (imgPreviewSrc) {
          setSafeHTML(imgTd, `
            <div class="cell-image-container" title="点击可更换本地图片预览" data-row="${rowIndex}">
              <div class="cell-image-box has-image">
                <img class="cell-image-preview" src="${escapeHtmlAttr(imgPreviewSrc)}" alt="预览" />
                <div class="cell-image-hover-mask">更换</div>
              </div>
              <span class="cell-image-name" title="${escapeHtmlAttr(taskDisplayName)}">${escapeHtmlAttr(taskDisplayName)}</span>
            </div>
          `);
        } else {
          setSafeHTML(imgTd, `
            <div class="cell-image-container" title="未关联图像，点击可直接选择本地图片预览" data-row="${rowIndex}">
              <div class="cell-image-box no-image">
                <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect>
                  <circle cx="8.5" cy="8.5" r="1.5"></circle>
                  <polyline points="21 15 16 10 5 21"></polyline>
                </svg>
                <span class="cell-image-pick-text">选图</span>
              </div>
              <span class="cell-image-name" title="${escapeHtmlAttr(taskDisplayName)}">${escapeHtmlAttr(taskDisplayName)}</span>
            </div>
          `);
        }
        const imgContainer = imgTd.querySelector(".cell-image-container");
        if (imgContainer) {
          imgContainer.addEventListener("click", () => pickLocalImageForSlot("start"));
        }
      }
      tr.appendChild(imgTd);

      // 2. 文本输入列
      const textTd = document.createElement("td");
      const textarea = document.createElement("textarea");
      textarea.className = "cell-textarea";
      textarea.value = task.text;
      textarea.placeholder = "输入提示词（支持换行，不再拆分为多个任务）...";
      textarea.addEventListener("change", (e) => {
        task.text = e.target.value;
        task.single_prompt = true;
        const linesCount = getTaskPromptEntries(task).length;
        task.status = extendArray(task.status, linesCount, "pending");
        task.message = extendArray(task.message, linesCount, "");
        task.downloaded = extendArray(task.downloaded, linesCount, false);
        saveState();
        renderTableStatusCell(tr, task, rowIndex);
      });
      textTd.appendChild(textarea);
      tr.appendChild(textTd);

      // 3. 模版下拉列
      const presetTd = document.createElement("td");
      const presetSelect = document.createElement("select");
      presetSelect.className = "cell-select";
      state.presets.forEach(p => {
        const opt = document.createElement("option");
        opt.value = p.name;
        opt.innerText = p.name;
        presetSelect.appendChild(opt);
      });
      presetSelect.value = task.preset || "无模版(直接填入)";
      presetSelect.addEventListener("change", (e) => {
        task.preset = e.target.value;
        saveState();
      });
      presetTd.appendChild(presetSelect);
      tr.appendChild(presetTd);

      // 4. 素材类型列
      const typeTd = document.createElement("td");
      const typeSelect = document.createElement("select");
      typeSelect.className = "cell-select";
      setSafeHTML(typeSelect, `
        <option value="VIDEO_FRAMES">帧模式 (默认)</option>
        <option value="VIDEO_REFERENCES">素材模式</option>
      `);
      typeSelect.value = task.footageType;
      typeSelect.addEventListener("change", (e) => {
        task.footageType = e.target.value;
        saveState();
      });
      typeTd.appendChild(typeSelect);
      tr.appendChild(typeTd);

      const durationTd = document.createElement("td");
      const durationInput = document.createElement("input");
      durationInput.type = "number";
      durationInput.min = "0.1";
      durationInput.step = "any";
      durationInput.className = "cell-select";
      durationInput.style.width = "100%";
      durationInput.value = task.duration ?? "";
      durationInput.placeholder = "自动";
      durationInput.title = "按此秒数提交；当前 Flow 模型不支持时会报错";
      durationInput.addEventListener("change", () => {
        try { task.duration = normalizeDuration(durationInput.value); saveState(); }
        catch (err) { showToast(err.message); durationInput.value = task.duration ?? ""; }
      });
      durationTd.appendChild(durationInput);

      // 每条任务独立的视频分辨率快捷切换（720p / 360p）
      const resSelect = document.createElement("select");
      resSelect.className = "cell-select";
      resSelect.style.cssText = "width: 100%; margin-top: 3px; font-size: 10px;";
      resSelect.title = "当前片段的独立视频分辨率（支持同批次内部分 720p + 部分 360p 混合执行）";
      setSafeHTML(resSelect, `
        <option value="VIDEO_RESOLUTION_720P">720p</option>
        <option value="VIDEO_RESOLUTION_360P">360p</option>
      `);
      const normTaskRes = String(task.resolution || state.settings.resolution || "VIDEO_RESOLUTION_720P").includes("360")
        ? "VIDEO_RESOLUTION_360P"
        : "VIDEO_RESOLUTION_720P";
      resSelect.value = normTaskRes;
      if (normTaskRes === "VIDEO_RESOLUTION_360P") {
        resSelect.style.color = "#0284c7";
        resSelect.style.fontWeight = "700";
      }
      resSelect.addEventListener("change", (e) => {
        task.resolution = e.target.value;
        resSelect.style.color = task.resolution === "VIDEO_RESOLUTION_360P" ? "#0284c7" : "";
        resSelect.style.fontWeight = task.resolution === "VIDEO_RESOLUTION_360P" ? "700" : "";
        saveState();
      });
      durationTd.appendChild(resSelect);
      tr.appendChild(durationTd);

      // 5. 生成数数量列
      const countTd = document.createElement("td");
      countTd.style.textAlign = "center";
      const countSelect = document.createElement("select");
      countSelect.className = "cell-select";
      countSelect.style.width = "100%";
      countSelect.style.minWidth = "0";
      [1, 2, 3, 4].forEach(v => {
        const opt = document.createElement("option");
        opt.value = v;
        opt.innerText = v;
        countSelect.appendChild(opt);
      });
      countSelect.value = task.count;
      countSelect.addEventListener("change", (e) => {
        task.count = parseInt(e.target.value, 10);
        saveState();
      });
      countTd.appendChild(countSelect);
      tr.appendChild(countTd);

      // 6. 状态与日志列
      const statusTd = document.createElement("td");
      statusTd.className = "status-cell-container";
      tr.appendChild(statusTd);
      renderTableStatusCell(tr, task, rowIndex);

      // 7. 操作列 (单项运行 + 手动下载并重命名 + 删除)
      const actionTd = document.createElement("td");
      actionTd.style.textAlign = "center";
      const actWrap = document.createElement("div");
      actWrap.style.cssText = "display:flex; flex-wrap:wrap; justify-content:center; align-items:center; gap:3px;";
      actionTd.appendChild(actWrap);

      const runBtn = document.createElement("button");
      runBtn.className = "flow-btn primary";
      runBtn.style.cssText = "padding: 3px 6px; font-size: 10px; border-radius: 4px; display: inline-flex; align-items: center; gap: 2px; background: #10b981; border: none; color: #fff; cursor: pointer;";
      runBtn.title = "仅运行当前这一项任务，生成并下载完毕后即停止";
      setSafeHTML(runBtn, `
        <svg width="9" height="9" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
        <span>单跑</span>
      `);
      runBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (batchPromise) {
          showToast("已有生成队列正在执行中，请先停止后再启动");
          return;
        }
        startBatch(rowIndex);
      });
      actWrap.appendChild(runBtn);

      const manualDlBtn = document.createElement("button");
      manualDlBtn.className = "flow-btn secondary";
      manualDlBtn.style.cssText = "padding: 3px 6px; font-size: 10px; border-radius: 4px; display: inline-flex; align-items: center; gap: 2px; background: #3b82f6; border: none; color: #fff; cursor: pointer;";
      manualDlBtn.title = `手动下载并重命名为 ${identity.videoFileName} (${identity.projectShort})\n同时自动复制完整保存路径到剪贴板；按住 Shift 点击可直接打开页面视频选择列表`;
      setSafeHTML(manualDlBtn, `
        <span>📥</span>
      `);
      manualDlBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        handleManualDownloadForTask(task, rowIndex, 0, !!e.shiftKey);
      });
      actWrap.appendChild(manualDlBtn);

      const delBtn = document.createElement("button");
      delBtn.className = "cell-btn-delete";
      delBtn.title = "单独删除此项任务配置";
      setSafeHTML(delBtn, `
        <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path><line x1="10" y1="11" x2="10" y2="17"></line><line x1="14" y1="11" x2="14" y2="17"></line></svg>
        <span>删</span>
      `);
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (batchPromise && rowIndex === state.currentIndex) {
          showToast("当前任务正在生成中，请先停止队列再删除该任务");
          return;
        }
        const taskName = `${identity.projectShort} #${identity.segmentNo} (${task.image?.displayName || ""})`;
        if (state.currentIndex > rowIndex) {
          state.currentIndex--;
        } else if (state.currentIndex === rowIndex) {
          state.currentLineIndex = 0;
        }
        state.tasks.splice(rowIndex, 1);
        renderTable();
        saveState();
        showToast(`已删除任务: ${taskName}`);
      });
      actWrap.appendChild(delBtn);
      tr.appendChild(actionTd);

      tbody.appendChild(tr);
    });
  }

  function renderTableStatusCell(rowElement, task, rowIndex) {
    const container = rowElement.querySelector(".status-cell-container");
    if (!container) return;
    
    container.replaceChildren();
    const lines = getTaskPromptEntries(task);
    const identity = parseTaskIdentity(task, rowIndex);
    
    if (lines.length === 0) {
      setSafeHTML(container, `<span style="color: var(--flow-text-secondary); font-size:12px;">待输入文本</span>`);
      return;
    }

    const wrapper = document.createElement("div");
    wrapper.style.cssText = "display:flex; flex-direction:column; gap:6px; max-height:86px; overflow-y:auto; padding-right:4px;";
    
    lines.forEach((line, lineIdx) => {
      const status = task.status[lineIdx] || "pending";
      const message = task.message[lineIdx] || "";
      
      const lineRow = document.createElement("div");
      lineRow.className = "status-line-row";
      
      let badgeHtml = "";
      if (status === "pending") {
        badgeHtml = `<span class="status-badge pending"><span style="width:6px; height:6px; border-radius:50%; background:#f59e0b; display:inline-block; box-shadow:0 0 6px #f59e0b; flex-shrink:0;"></span>等待</span>`;
      } else if (status === "generating") {
        badgeHtml = `<span class="status-badge generating"><span class="spinner"></span>生成中</span>`;
      } else if (status === "success") {
        badgeHtml = `<span class="status-badge success">✓ 成功</span>`;
      } else if (status === "failed") {
        badgeHtml = `<span class="status-badge failed" title="${escapeHtmlAttr(message)}">✗ 失败</span>`;
      }

      const seqPrefix = `#${identity.segmentNo}`;
      const displayPreview = String(line || "").replace(/\s+/g, " ").trim();
      const hasBoundVideo = !!(task.mediaBindings?.[lineIdx]?.schema === 2 && Array.isArray(task.mediaBindings?.[lineIdx]?.mediaIds) && task.mediaBindings[lineIdx].mediaIds.length > 0);
      setSafeHTML(lineRow, `
        <span class="status-line-text" title="${escapeHtmlAttr(`[${identity.projectShort} ${seqPrefix}] ${message ? message + ' | ' : ''}${line}`)}">${escapeHtmlAttr(seqPrefix)}: ${escapeHtmlAttr(displayPreview)}</span>
        <div class="status-line-actions">
          ${badgeHtml}
          ${status !== "pending" && status !== "generating" ? `
            <button class="flow-btn secondary btn-line-reset" data-line="${lineIdx}">${hasBoundVideo && status === "failed" ? "重试下载" : "重置"}</button>
          ` : ""}
        </div>
      `);

      // 绑定行重置功能
      const resetBtn = lineRow.querySelector(".btn-line-reset");
      if (resetBtn) {
        resetBtn.addEventListener("click", (e) => {
          const lIdx = parseInt(e.currentTarget.dataset.line, 10);
          const previousStatus = task.status[lIdx];
          task.status[lIdx] = "pending";
          const retryDownload = previousStatus !== "success" && !!(task.mediaBindings?.[lIdx]?.schema === 2 && Array.isArray(task.mediaBindings?.[lIdx]?.mediaIds) && task.mediaBindings[lIdx].mediaIds.length > 0);
          task.message[lIdx] = retryDownload ? "等待重新下载已生成的视频" : "已重置等待生成";
          task.downloaded[lIdx] = false;
          if (!retryDownload && task.videoUrls) task.videoUrls[lIdx] = null;
          if (!retryDownload && task.downloadIds) task.downloadIds[lIdx] = null;
          if (!retryDownload && task.mediaBindings) task.mediaBindings[lIdx] = null;
          saveState();
          renderTableStatusCell(rowElement, task, rowIndex);
          if (retryDownload) startBatch();
        });
      }

      wrapper.appendChild(lineRow);
    });

    container.appendChild(wrapper);
  }

  // ----------------------------------------------------
  // 7. 按需后台防休眠保活引擎与页面遮罩清理
  // ----------------------------------------------------
  let keepAliveAudioCtx = null;
  let keepAliveOsc = null;
  let keepAliveGestureHandler = null;
  let setDomWatcherActive = () => {};

  function removeKeepAliveGestureListeners() {
    if (!keepAliveGestureHandler) return;
    try { window.removeEventListener("pointerdown", keepAliveGestureHandler, true); } catch (_) {}
    try { window.removeEventListener("keydown", keepAliveGestureHandler, true); } catch (_) {}
    keepAliveGestureHandler = null;
  }

  function enableTabKeepAlive() {
    try {
      if (typeof window.__flowSetKeepAwake === "function") window.__flowSetKeepAwake(true);
      else window.__flowKeepAwakeActive = true;
    } catch (_) {}
    try { setDomWatcherActive(true); } catch (_) {}
    try {
      if (typeof sendToExtension === "function") {
        sendToExtension("keepTabAwake", {}).catch(() => {});
      }
    } catch (_) {}
    try {
      if (!keepAliveAudioCtx) {
        const AudioCtxClass = window.AudioContext || window.webkitAudioContext;
        if (AudioCtxClass) {
          keepAliveAudioCtx = new AudioCtxClass();
          keepAliveOsc = keepAliveAudioCtx.createOscillator();
          const gain = keepAliveAudioCtx.createGain();
          gain.gain.value = 0.00001; // 人耳绝对静音 (几乎为 0)，作为 Web Lock + SW 不限频时钟之外的补充保活
          keepAliveOsc.connect(gain);
          gain.connect(keepAliveAudioCtx.destination);
          keepAliveOsc.start();
          if (keepAliveAudioCtx.state === "suspended") {
            keepAliveAudioCtx.resume().catch(() => {});
          }
          if (!keepAliveGestureHandler) {
            keepAliveGestureHandler = () => {
              if (keepAliveAudioCtx && keepAliveAudioCtx.state === "suspended") {
                keepAliveAudioCtx.resume().catch(() => {});
              }
              removeKeepAliveGestureListeners();
            };
            window.addEventListener("pointerdown", keepAliveGestureHandler, { capture: true, passive: true });
            window.addEventListener("keydown", keepAliveGestureHandler, { capture: true, passive: true });
          }
          console.log("[FlowUI] 已激活抗遮挡后台保活引擎（Web Lock + 后台不限频时钟 + 合并 rAF + 静默音频辅助）！");
        }
      } else if (keepAliveAudioCtx.state === "suspended") {
        keepAliveAudioCtx.resume().catch(() => {});
      }
    } catch (e) {
      console.warn("[FlowUI] 启用音频防休眠提示:", e);
    }
  }

  function disableTabKeepAlive() {
    try {
      if (typeof window.__flowSetKeepAwake === "function") window.__flowSetKeepAwake(false);
      else window.__flowKeepAwakeActive = false;
    } catch (_) {}
    try { setDomWatcherActive(false); } catch (_) {}
    removeKeepAliveGestureListeners();
    try {
      if (keepAliveOsc) {
        keepAliveOsc.stop();
        keepAliveOsc.disconnect();
        keepAliveOsc = null;
      }
      if (keepAliveAudioCtx) {
        keepAliveAudioCtx.close().catch(() => {});
        keepAliveAudioCtx = null;
      }
      console.log("[FlowUI] 已停用抗遮挡后台保活引擎");
    } catch (e) {}
  }

  // 清理 Flow 页面上的历史弹窗、菜单、全屏预览与 backdrop，保证操作视口清空
  async function cleanupPageOverlays() {
    try {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
      const backdrops = document.querySelectorAll(".cdk-overlay-backdrop");
      backdrops.forEach(bd => {
        try { bd.click(); } catch (_) {}
      });

      // 若意外打开了素材/大图详情面板，自动点击返回或关闭按钮退出大图模式（兼容简中/繁中/英文）
      const detailExitBtn = document.querySelector(
        "button[aria-label='返回'], button[aria-label='Back'], button[aria-label='关闭'], button[aria-label='關閉'], button[aria-label='Close'], .asset-detail-back, flow-asset-detail button:first-child"
      );
      if (detailExitBtn && !detailExitBtn.disabled) {
        console.log("[FlowUI] 检测到大图/素材详情面板，自动点击退出");
        try { detailExitBtn.click(); } catch (_) {}
      }

      const mainContainer = document.querySelector("flow-project-page, .project-container, body");
      if (mainContainer) {
        mainContainer.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      }
      await delay(200);
    } catch (e) {
      console.warn("[FlowUI] 清理页面遮罩提示:", e);
    }
  }

  // 查找 Google Flow 提示词框右上角的“清除提示” (✕) 按钮
  function findFlowClearPromptButton() {
    const isVisible = (el) => {
      if (!el || !el.isConnected || el.closest("#flow-batch-root")) return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && getComputedStyle(el).visibility !== "hidden" && getComputedStyle(el).display !== "none";
    };

    const editor = document.querySelector("flow-rich-text-editor div.ProseMirror") ||
                   document.querySelector("div.ProseMirror[contenteditable='true']");
    const promptRoot = editor?.closest("flow-prompt-box, .base-prompt-box, .prompt-box-container, .prompt-box, form") ||
                       document.querySelector("flow-prompt-box, .base-prompt-box, .prompt-box-container, .prompt-box") ||
                       document.querySelector("flow-ingredient-bar, .prompt-ingredient-bar")?.parentElement;
    if (!promptRoot) return null;

    const getTooltipAndLabelText = (btn) => {
      const parts = [
        btn.getAttribute("aria-label") || "",
        btn.getAttribute("title") || "",
        btn.getAttribute("data-tooltip") || "",
        btn.getAttribute("mattooltip") || "",
        btn.getAttribute("ng-reflect-message") || ""
      ];
      const describedBy = btn.getAttribute("aria-describedby");
      if (describedBy) {
        for (const id of describedBy.split(/\s+/)) {
          const tipEl = id ? document.getElementById(id) : null;
          if (tipEl) parts.push(tipEl.textContent || "");
        }
      }
      return parts.join(" ").trim();
    };

    // 1. 优先匹配带有“清除提示 / Clear prompt”语义或 .clear-button 类名的按钮（全面兼容简中、繁中、英文）
    const allButtons = Array.from(promptRoot.querySelectorAll("button")).filter(isVisible);
    for (const btn of allButtons) {
      const metaText = getTooltipAndLabelText(btn);
      if (/(清除提示|清除提示词|清除提示詞|清除指令|清空提示|清空指令|清空输入|清空輸入|清除输入|清除輸入|清除内容|清除內容|重设提示|重設提示|重置提示|clear\s*prompt|clear\s*input|reset\s*prompt|^clear$)/i.test(metaText)) {
        return btn;
      }
      if (btn.classList.contains("clear-button") || btn.classList.contains("clear-prompt-button") || btn.classList.contains("prompt-clear-button")) {
        return btn;
      }
    }

    // 2. 在 flow-ingredient-bar 或提示词框顶部栏中查找右上角包含 close / clear 图标的按钮（排除首尾帧槽位内部按钮与生成按钮）
    const ingredientBar = promptRoot.querySelector("flow-ingredient-bar, .prompt-ingredient-bar") || promptRoot;
    const closeCandidates = Array.from(ingredientBar.querySelectorAll("button")).filter(btn => {
      if (!isVisible(btn)) return false;
      if (btn.classList.contains("empty-chip") || btn.classList.contains("generate-icon-button")) return false;
      if (btn.closest(".frame-trigger") || btn.closest("flow-generate-icon-button")) return false;
      const iconEls = Array.from(btn.querySelectorAll("mat-icon, .google-symbols, i, span"));
      const hasCloseIcon = iconEls.some(ic => /^(close|clear|cancel)$/i.test((ic.textContent || "").trim()));
      const rawTxt = (btn.textContent || "").trim();
      return hasCloseIcon || /^(close|clear|✕|×)$/i.test(rawTxt);
    });

    if (closeCandidates.length > 0) {
      // 取最靠右上角的关闭按钮
      closeCandidates.sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right);
      return closeCandidates[0];
    }

    return null;
  }

  // 在任务切换或新任务填入前，点击“清除提示”按钮彻底清空上一个任务残留的图片与描述词
  async function clearFlowPromptBox(reason = "切换下一任务前清理") {
    try {
      await cleanupPageOverlays();

      const simulateRealClick = (el) => {
        if (!el) return;
        const rect = el.getBoundingClientRect();
        const cx = rect.width > 0 ? Math.round(rect.left + rect.width / 2) : 0;
        const cy = rect.height > 0 ? Math.round(rect.top + rect.height / 2) : 0;
        try {
          if (typeof PointerEvent !== "undefined") {
            el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 1 }));
            el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 0 }));
          }
          el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
          el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 0 }));
        } catch (_) {}
        try { el.click(); } catch (_) {}
      };

      // 1. 优先点击 Google Flow 原生的“清除提示” (✕) 按钮（可一次性清除图片和描述词）
      const clearBtn = findFlowClearPromptButton();
      if (clearBtn && !clearBtn.disabled) {
        console.log(`[FlowUI] 🧹 正在点击“清除提示”按钮 (${reason})...`);
        simulateRealClick(clearBtn);
        await delay(450);

        // 若页面弹出确认框（部分版本清空可能无需确认，如有确认按钮则自动点击）
        const confirmBtn = Array.from(document.querySelectorAll(".cdk-overlay-container button, [role='dialog'] button")).find(b => {
          const t = ((b.textContent || "") + " " + (b.getAttribute("aria-label") || "")).trim();
          return /(清除|清空|确认|確認|确定|確定|clear|confirm|delete)/i.test(t) && !/(取消|cancel)/i.test(t);
        });
        if (confirmBtn) {
          simulateRealClick(confirmBtn);
          await delay(300);
        }
      }

      // 2. 检查是否仍有残留的首帧图片/素材芯片，若有则再次点击清除或移除按钮
      const ingredientBar = document.querySelector("flow-ingredient-bar.prompt-ingredient-bar, .prompt-ingredient-bar, flow-ingredient-bar");
      if (ingredientBar) {
        const hasResidualImage = !!ingredientBar.querySelector("img, flow-tile, flow-media-tile, flow-ingredient-chip, flow-voice-ingredient-chip, .ingredient-chip, .voice-chip, mat-chip");
        if (hasResidualImage) {
          const retryClearBtn = findFlowClearPromptButton();
          if (retryClearBtn && !retryClearBtn.disabled) {
            console.log("[FlowUI] 🧹 检测到仍有残留图片/语音素材，二次点击“清除提示”按钮...");
            simulateRealClick(retryClearBtn);
            await delay(400);
          }
          // 兜底：若芯片上带有独立的移除/删除小按钮（或帧槽位/参考图/语音芯片），逐一点击移除
          const chipRemoveBtns = Array.from(ingredientBar.querySelectorAll(
            "button[aria-label*='移除'], button[aria-label*='删除'], button[aria-label*='刪除'], button[aria-label*='Remove' i], .chip-remove, .remove-button, flow-ingredient-chip button.chip-container, flow-voice-ingredient-chip button.chip-container, .frame-trigger flow-image-ingredient-chip button.chip-container"
          ));
          for (const rmBtn of chipRemoveBtns) {
            simulateRealClick(rmBtn);
            await delay(200);
          }
          if (chipRemoveBtns.length > 0) {
            await cleanupPageOverlays();
          }
        }
      }

      // 3. 检查 ProseMirror 描述词输入框是否已彻底清空；若仍有残留旧文案，强制执行清空事务
      const editor = document.querySelector("flow-rich-text-editor div.ProseMirror") ||
                     document.querySelector("div.ProseMirror[contenteditable='true']");
      if (editor && (editor.textContent || "").trim().length > 0) {
        console.log("[FlowUI] 🧹 检测到输入框仍有残留描述词，正在强制清空 ProseMirror 文本...");
        try { editor.focus(); } catch (_) {}

        if (editor.pmViewDesc && editor.pmViewDesc.view) {
          try {
            const view = editor.pmViewDesc.view;
            const tr = view.state.tr.delete(0, view.state.doc.content.size);
            view.dispatch(tr);
          } catch (_) {}
        }

        if ((editor.textContent || "").trim().length > 0) {
          try {
            const sel = window.getSelection();
            const range = document.createRange();
            range.selectNodeContents(editor);
            sel.removeAllRanges();
            sel.addRange(range);
            document.execCommand("delete", false, null);
          } catch (_) {}
        }

        if ((editor.textContent || "").trim().length > 0) {
          setSafeHTML(editor, "<p><br></p>");
        }

        editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "deleteContentBackward", data: null }));
        editor.dispatchEvent(new Event("input", { bubbles: true }));
        editor.dispatchEvent(new Event("change", { bubbles: true }));
      }

      // 4. 同步重置 promptBoxStore 状态（若存在）
      try {
        const actions = window.promptBoxStore?.getState?.()?.actions;
        if (actions) {
          actions.clear?.();
          actions.reset?.();
          actions.setText?.("");
          actions.setPrompt?.("");
        }
      } catch (_) {}

      await delay(250);
      console.log(`[FlowUI] ✅ 提示词框与图片槽位清理完成 (${reason})`);
    } catch (e) {
      console.warn("[FlowUI] 清理提示词框时发生异常 (继续执行):", e);
    }
  }

  let isStopRequested = false;

  let batchPromise = null;
  function startBatch(singleRowIndex = null) {
    if (batchPromise) return batchPromise;
    isStopRequested = false;
    document.querySelectorAll("#flow-tasks-table input, #flow-tasks-table textarea, #flow-tasks-table select, #flow-tasks-table button").forEach(el => el.disabled = true);
    document.getElementById("btn-start-batch")?.style.setProperty("display", "none", "important");
    document.getElementById("btn-stop-batch")?.style.setProperty("display", "inline-flex", "important");
    batchPromise = runBatch(singleRowIndex).catch(err => {
      console.error("[Batch] 队列异常", err);
      showToast(`队列停止：${err.message}`, 6000);
    }).finally(() => {
      onBatchFinished();
      document.querySelectorAll("#flow-tasks-table input, #flow-tasks-table textarea, #flow-tasks-table select, #flow-tasks-table button").forEach(el => el.disabled = false);
      batchPromise = null;
    });
    return batchPromise;
  }

  // ====================================================
  // 7.5 Google Vids 专属逐个任务自动化生成与下载引擎 (兼容简中/繁中/英文)
  // ====================================================
  function isVidsModalVisible(el) {
    if (!el || !el.isConnected) return false;
    const cs = getComputedStyle(el);
    if (!cs || cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity || "1") <= 0.05) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 120 && r.height > 120;
  }

  function findVidsWelcomeDialog() {
    const primary = document.querySelector('#insertabletemplates-dialog-notforstyling[role="dialog"], #insertabletemplates-dialog-notforstyling');
    if (primary && isVidsModalVisible(primary)) return primary;

    const welcomeRe = /讓我們開始創作|让我们开始创作|開始創作吧|开始创作吧|Let'?s start creating|Start creating|空白影片|空白视频|Blank video/i;
    const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'));
    for (const dlg of dialogs) {
      if (dlg.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog, #flow-batch-panel")) continue;
      if (!isVidsModalVisible(dlg)) continue;
      if (welcomeRe.test(dlg.innerText || dlg.textContent || "")) return dlg;
    }

    const entryBtn = document.querySelector("button.appsDocsGettingStartedEntryPointSelectionViewButton");
    if (entryBtn) {
      const wrap = entryBtn.closest('[role="dialog"], [aria-modal="true"], .modal-dialog');
      if (wrap && isVidsModalVisible(wrap)) return wrap;
      let p = entryBtn.parentElement;
      for (let i = 0; i < 8 && p && p !== document.body; i++, p = p.parentElement) {
        const cs = getComputedStyle(p);
        const r = p.getBoundingClientRect();
        if ((cs.position === "fixed" || cs.position === "absolute") && r.width >= 300 && r.height >= 200 && isVidsModalVisible(p)) {
          return p;
        }
      }
    }
    return null;
  }

  function findVidsWelcomeCloseButton(dlg) {
    if (!dlg) return null;
    const directBtns = Array.from(dlg.querySelectorAll(
      'button[aria-label*="關閉"], button[aria-label*="关闭"], button[aria-label*="Close" i], ' +
      '[role="button"][aria-label*="關閉"], [role="button"][aria-label*="关闭"], [role="button"][aria-label*="Close" i], ' +
      'button[data-tooltip*="關閉"], button[data-tooltip*="关闭"], button[data-tooltip*="Close" i], ' +
      '[role="button"][data-tooltip*="關閉"], [role="button"][data-tooltip*="关闭"], [role="button"][data-tooltip*="Close" i], ' +
      'button[title*="關閉"], button[title*="关闭"], button[title*="Close" i], ' +
      '[role="button"][title*="關閉"], [role="button"][title*="关闭"], [role="button"][title*="Close" i]'
    ));
    const dlgRect = dlg.getBoundingClientRect();
    const excludeTxtRe = /(橫向|横向|直向|竖向|正方形|Landscape|Portrait|Square|影片|视频|video|升級|升级|upgrade|範本|范本|template)/i;
    for (const btn of directBtns) {
      const r = btn.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) continue;
      if (excludeTxtRe.test((btn.innerText || btn.textContent || "").trim())) continue;
      return btn;
    }

    // 兜底：匹配弹窗右上角的小型 X 图标按钮
    const cornerCands = Array.from(dlg.querySelectorAll('button, [role="button"]')).filter((btn) => {
      const r = btn.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0 || r.width > 72 || r.height > 72) return false;
      if (r.top > dlgRect.top + 110 || r.right < dlgRect.right - 110) return false;
      const txt = (btn.innerText || btn.textContent || "").replace(/\s+/g, "").toLowerCase();
      if (excludeTxtRe.test(txt)) return false;
      return txt === "" || txt === "×" || txt === "✕" || txt === "✖" || txt === "x" || txt === "close";
    });
    if (cornerCands.length) {
      cornerCands.sort((a, b) => {
        const ra = a.getBoundingClientRect();
        const rb = b.getBoundingClientRect();
        return (ra.top - rb.top) || (rb.right - ra.right);
      });
      return cornerCands[0];
    }
    return null;
  }

  function dispatchVidsEscape(targetEl) {
    const targets = [targetEl, document.activeElement, document.body, document].filter(Boolean);
    for (const t of targets) {
      try {
        t.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true }));
        t.dispatchEvent(new KeyboardEvent("keyup", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true }));
      } catch (_) {}
    }
  }

  async function dismissVidsWelcomeDialog(opts = {}) {
    const maxAttempts = Math.max(1, Number(opts.maxAttempts) || 5);
    for (let attempt = 0; attempt < maxAttempts; attempt++) {
      const dlg = findVidsWelcomeDialog();
      if (!dlg) return true;

      if (attempt === 0 || attempt === 1) {
        const closeBtn = findVidsWelcomeCloseButton(dlg);
        if (closeBtn) {
          console.log(`[Vids] 检测到欢迎弹窗，自动点击右上角关闭(×)按钮 (第 ${attempt + 1} 次)...`);
          simulateClick(closeBtn);
          if (attempt === 1) {
            try { closeBtn.click(); } catch (_) {}
          }
        } else {
          dispatchVidsEscape(dlg);
        }
      } else if (attempt === 2) {
        const videogenEntryBtn = dlg.querySelector("button.appsDocsGettingStartedEntryPointSelectionViewButton.videogen") ||
          Array.from(dlg.querySelectorAll('button, [role="button"]')).find((b) =>
            /(製作|產生|生成)\s*AI\s*(影片|视频)|Create\s*AI\s*video/i.test((b.innerText || b.textContent || "").trim())
          );
        if (videogenEntryBtn) {
          console.log("[Vids] 欢迎弹窗未通过×关闭，尝试点击 [製作 AI 影片 / 生成 AI 视频] 入口...");
          simulateClick(videogenEntryBtn);
        } else {
          dispatchVidsEscape(dlg);
        }
      } else if (attempt === 3) {
        const blankBtn = Array.from(dlg.querySelectorAll('button, [role="button"]')).find((b) =>
          /(空白影片|空白视频|Blank video)/i.test((b.innerText || b.textContent || "").trim()) &&
          !/(升級|升级|upgrade|premium)/i.test((b.innerText || b.textContent || "").trim())
        );
        if (blankBtn) {
          console.log("[Vids] 欢迎弹窗未关闭，尝试点击 [+ 空白影片]...");
          simulateClick(blankBtn);
        } else {
          dispatchVidsEscape(dlg);
        }
      } else {
        dispatchVidsEscape(dlg);
      }

      await delay(450);
      if (!findVidsWelcomeDialog()) {
        console.log("[Vids] ✅ 欢迎弹窗已自动关闭");
        return true;
      }
    }
    console.warn("[Vids] ⚠️ 欢迎弹窗多次尝试后仍可见，请检查页面结构或手动点击 ×");
    return false;
  }

  async function ensureVidsSidebarAndAnimateTab() {
    // 1. 若存在初始模板欢迎弹窗（兼容 position: fixed 及简中/繁中/英文），自动关闭
    await dismissVidsWelcomeDialog({ maxAttempts: 5 });

    // 2. 确保右侧“AI 视频片段”侧边栏处于打开状态（兼容简中/繁中/英文）
    const isSidebarOpen = () => {
      const sb = document.querySelector(".appsDocsAiGenerativeaiVideoUiSidebarWizVideogensidebarSidebarContent, .appsDocsAiGenerativeaiVideoUiSidebarWizVideogensidebarWideSideSheet");
      return !!(sb && sb.offsetParent !== null && sb.getBoundingClientRect().width > 100);
    };

    if (!isSidebarOpen()) {
      let railBtn = document.getElementById("content-library-rail-video-generation-element") ||
                    document.querySelector(
                      '[aria-label="生成 AI 视频片段"], [aria-label="產生 AI 影片片段"], [aria-label="生成 AI 影片片段"], ' +
                      '[aria-label*="AI 视频"], [aria-label*="AI 影片"], [aria-label*="AI video" i], ' +
                      '[data-tooltip="AI 视频片段"], [data-tooltip="AI 影片片段"], [data-tooltip*="AI video" i]'
                    );
      if (!railBtn) {
        railBtn = Array.from(document.querySelectorAll('button, [role="button"], [role="tab"]')).find((el) => {
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0 || r.left < window.innerWidth - 120) return false;
          const t = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
          return /^(AI\s*影片|AI\s*视频|AI\s*video|Veo)$/i.test(t);
        }) || null;
      }
      if (railBtn) {
        console.log("[Vids] 正在点击右侧边栏按钮打开 [AI 视频片段] 面板...");
        simulateClick(railBtn);
        for (let w = 0; w < 12; w++) {
          await delay(500);
          if (isSidebarOpen()) break;
        }
      }
    }

    // 3. 确保切换到“添加动画”/“加入動畫”/“Animate”标签页（或第 2 个 Tab）并校验切换真正生效
    let animateTab = null;
    const animateRe = /(添加动画|加入動畫|新增動畫|加上動畫|動畫|动画|Animate|Add animation|Image)/i;
    const findAnimateTab = () => {
      const tabs = Array.from(document.querySelectorAll('button.collapsiblePromptBoxTabButton[role="tab"], button.collapsiblePromptBoxTabButton, .collapsiblePromptBoxContainerWithTabs button[role="tab"]'));
      return tabs.find(b => animateRe.test(b.textContent || "") || animateRe.test(b.getAttribute("aria-label") || "")) ||
             (tabs.length >= 2 ? tabs[1] : null);
    };
    for (let w = 0; w < 12; w++) {
      animateTab = findAnimateTab();
      if (animateTab) break;
      await delay(400);
    }

    if (animateTab && animateTab.getAttribute("aria-selected") !== "true") {
      for (let t = 0; t < 2; t++) {
        console.log(`[Vids] 正在切换到 [添加动画 / 加入動畫 / Animate] 标签页 (尝试 ${t + 1}/2)...`);
        simulateClick(animateTab);
        let selected = false;
        for (let w = 0; w < 6; w++) {
          await delay(350);
          animateTab = findAnimateTab() || animateTab;
          if (animateTab.getAttribute("aria-selected") === "true") {
            selected = true;
            break;
          }
        }
        if (selected) {
          console.log("[Vids] ✅ 已确认切换到 [添加动画 / 加入動畫 / Animate] 标签页");
          break;
        }
      }
    }
  }

  async function ensureVidsPromptBoxExpanded() {
    for (let attempt = 0; attempt < 6; attempt++) {
      const container = document.querySelector(".collapsiblePromptBoxContainerWithTabs");
      const toggleBtn = document.querySelector("button.collapsiblePromptBoxToggleExpansionButton");
      const genBtn = document.querySelector("button.collapsiblePromptBoxGenerateButton");
      const genBtnVisible = !!(genBtn && genBtn.offsetParent !== null && genBtn.getBoundingClientRect().height > 0);
      const isExpandedClass = container ? container.classList.contains("collapsiblePromptBoxContainerWithTabsExpanded") : true;
      const toggleLabel = toggleBtn ? (toggleBtn.getAttribute("aria-label") || "").trim() : "";

      if (isExpandedClass && genBtnVisible && !/^(展开|展開|Expand)$/i.test(toggleLabel)) {
        return true;
      }
      if (toggleBtn && toggleBtn.offsetParent !== null) {
        console.log(`[Vids] 提示词框当前处于收起状态 (aria-label="${toggleLabel}")，点击展开...`);
        simulateClick(toggleBtn);
        await delay(500);
      } else if (container) {
        simulateClick(container);
        await delay(500);
      } else {
        await delay(400);
      }
    }
    return true;
  }

  async function expandAndClearVidsPromptBox() {
    // 1. 先确保提示词框已展开（Vids 每次提交生成后会自动收起提示词框）
    await ensureVidsPromptBoxExpanded();
    await delay(250);

    // 2. 点击“清除”/“Clear”按钮（同时清除上一次的提示词与已上传图片）
    const clearRe = /(清除|清空|Clear)/i;
    const clearBtn = document.querySelector("button.promptTextAreaMenuBarClearLabel") ||
                     Array.from(document.querySelectorAll(".promptTextAreaMenuBarRightActions button, .promptTextAreaMenuBarV2Container button"))
                       .find(b => clearRe.test((b.textContent || "").trim()) || clearRe.test(b.getAttribute("data-tooltip") || "") || clearRe.test(b.getAttribute("aria-label") || ""));
    if (clearBtn && clearBtn.offsetParent !== null && !clearBtn.disabled && clearBtn.getAttribute("aria-disabled") !== "true") {
      console.log("[Vids] 点击 [清除] 按钮清空上一任务的提示词与图片...");
      simulateClick(clearBtn);
      await delay(500);
    }

    // 3. 保底检查：确认上一任务的残留图片预览已被彻底移除（最多轮询 8 次，必要时再次点击移除按钮）
    const findRemoveImgBtn = () => document.querySelector(
      'button.removeInputButtonButton, .removeInputButtonContainer button, ' +
      'button[aria-label="移除图片"], button[aria-label="移除圖片"], button[aria-label="移除圖像"], button[aria-label*="Remove" i]'
    );
    let removeImgBtn = findRemoveImgBtn();
    if (removeImgBtn && removeImgBtn.offsetParent !== null) {
      console.log("[Vids] 点击 [移除图片] 按钮清理残留图片...");
      simulateClick(removeImgBtn);
      await delay(350);
    }
    for (let w = 0; w < 8; w++) {
      const st = inspectVidsImageUploadState();
      if (!st.hasElement) break;
      removeImgBtn = findRemoveImgBtn();
      if (removeImgBtn && removeImgBtn.offsetParent !== null) {
        console.log("[Vids] 检测到上一任务图片仍未清空，再次点击 [移除图片]...");
        simulateClick(removeImgBtn);
      }
      await delay(350);
    }

    // 4. 保底检查：若输入框仍有残留文字，清空输入框
    const editor = document.querySelector("div.promptTextAreaPromptRichTextInputInternal[contenteditable='true'], [jsname='ZeIRi'][role='textbox']");
    if (editor && (editor.textContent || "").trim().length > 0) {
      try {
        editor.focus();
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(editor);
        sel.removeAllRanges();
        sel.addRange(range);
        document.execCommand("delete", false, null);
      } catch (_) {}
      if ((editor.textContent || "").trim().length > 0) {
        editor.textContent = "";
      }
      editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "deleteContentBackward" }));
      await delay(250);
    }
  }

  // 设置 Vids「视频时长」滑块：读取滑块真实范围（Omni 1.2: 3-15 秒；旧模型: 3-10 秒），
  // 自动测量 GM3 滑块真实有效轨道（含手柄宽度内缩校准）+ 闭环读取页面真实秒数标签逐步修正 + 原生硬件点击与 Wiz change 事件三级兜底
  async function setVidsDurationSlider(popover, sliderInput, wantSeconds) {
    const num = (v, d) => { const n = Number(v); return Number.isFinite(n) ? n : d; };
    const min = num(sliderInput.getAttribute("min") ?? sliderInput.min, 3);
    const max = num(sliderInput.getAttribute("max") ?? sliderInput.max, 15);
    const step = num(sliderInput.getAttribute("step") ?? sliderInput.step, 1) || 1;
    let target = Math.round(num(wantSeconds, 8) / step) * step;
    if (target > max) {
      console.warn(`[Vids] ⚠️ 目标时长 ${wantSeconds}s 超过当前模型支持的最大值 ${max}s，已改为 ${max}s`);
      target = max;
    }
    if (target < min) {
      console.warn(`[Vids] ⚠️ 目标时长 ${wantSeconds}s 低于当前模型支持的最小值 ${min}s，已改为 ${min}s`);
      target = min;
    }

    const sliderRoot = sliderInput.closest(".javascriptMaterialdesignGm3WizSlider-slider") || sliderInput.parentElement?.parentElement || popover;
    const labelEl = () => popover.querySelector(".appsDocsAiGenerativeaiVideoUiSidebarWizVideogencreationviewMenubuttonsMenubuttonDurationLabel");

    // 严格从 Vids 真实 Wiz UI 状态（右侧秒数标签 / 进度变量 / aria-valuetext）读取已生效秒数，绝不误信未生效的 input.value
    const readUiVerifiedSeconds = () => {
      const lblText = String(labelEl()?.textContent || "").trim();
      const lm = lblText.match(/(\d+(?:\.\d+)?)/);
      if (lm) {
        const lv = Number(lm[1]);
        if (Number.isFinite(lv)) return Math.round(lv / step) * step;
      }
      const pctStr = (sliderRoot.style && sliderRoot.style.getPropertyValue("--thumb-end-pct")) ||
                     (labelEl()?.style && labelEl().style.getPropertyValue("--slider-progress-ratio")) || "";
      const pct = parseFloat(pctStr);
      if (Number.isFinite(pct) && max > min) {
        return Math.round((min + pct * (max - min)) / step) * step;
      }
      const ariaM = String(sliderInput.getAttribute("aria-valuetext") || "").match(/(\d+(?:\.\d+)?)/);
      if (ariaM) return Math.round(Number(ariaM[1]) / step) * step;
      return NaN;
    };

    const readActualSeconds = () => {
      const uiSec = readUiVerifiedSeconds();
      if (Number.isFinite(uiSec)) return uiSec;
      const iv = num(sliderInput.value, NaN);
      return Number.isFinite(iv) ? Math.round(iv / step) * step : NaN;
    };

    // 等待弹窗展开动画稳定（避免 MenuSurface scale 动画未结束导致轨道宽度偏小、点击位置按比例偏移）
    let prevW = 0;
    for (let w = 0; w < 8; w++) {
      const rw = sliderRoot.getBoundingClientRect().width;
      if (rw > 40 && Math.abs(rw - prevW) < 0.5) break;
      prevW = rw;
      await delay(100);
    }

    const initSec = readActualSeconds();
    if (initSec === target) {
      console.log(`[Vids] 视频时长已经是 ${target}s（滑块范围 ${min}-${max}s）`);
      return target;
    }

    // 计算滑块有效轨道左右端点 [xMin, xMax]：
    // GM3 Slider 的 thumb 采用 style="left: P%; transform: translateX(-P%)"，因此 0% 对应 sliderLeft + thumbW/2，100% 对应 sliderRight - thumbW/2；
    // 同时用当前已知秒数对应的真实手柄圆心位置做自动比对校准，兼容任何 CSS 布局变体。
    const measureRail = () => {
      const track = sliderRoot.querySelector(".javascriptMaterialdesignGm3WizSlider-slider__track") || sliderRoot;
      const sRect = sliderRoot.getBoundingClientRect();
      const tRect = track.getBoundingClientRect();
      const thumbEl = sliderRoot.querySelector(".javascriptMaterialdesignGm3WizSlider-slider__thumb");
      const knobEl = sliderRoot.querySelector(".javascriptMaterialdesignGm3WizSlider-slider__thumb-knob") || thumbEl;
      const thumbW = thumbEl ? thumbEl.getBoundingClientRect().width : 0;

      let xMin = tRect.left;
      let xMax = tRect.right;
      if (sRect.width > 40 && thumbW > 4 && thumbW < sRect.width * 0.45) {
        const insetMin = sRect.left + thumbW / 2;
        const insetMax = sRect.right - thumbW / 2;
        const curSec = readActualSeconds();
        const curPct = (Number.isFinite(curSec) && max > min) ? (curSec - min) / (max - min) : NaN;
        if (knobEl && Number.isFinite(curPct)) {
          const kRect = knobEl.getBoundingClientRect();
          if (kRect.width > 0) {
            const kCenter = kRect.left + kRect.width / 2;
            const predInset = insetMin + curPct * (insetMax - insetMin);
            const predTrack = tRect.left + curPct * tRect.width;
            if (Math.abs(predInset - kCenter) <= Math.abs(predTrack - kCenter) + 1.5) {
              xMin = insetMin;
              xMax = insetMax;
            }
          } else {
            xMin = insetMin;
            xMax = insetMax;
          }
        } else {
          xMin = insetMin;
          xMax = insetMax;
        }
      }
      const centerY = Math.round(tRect.top + tRect.height / 2);
      return { track, sRect, tRect, xMin, xMax, span: Math.max(10, xMax - xMin), centerY };
    };

    const dispatchTrackPointerClick = (rail, clientX, clientY) => {
      const cx = Math.round(Math.max(rail.sRect.left + 1, Math.min(rail.sRect.right - 1, clientX)));
      const cy = Math.round(clientY);
      const downInit = {
        bubbles: true, cancelable: true, composed: true, view: window,
        clientX: cx, clientY: cy, pointerId: 1, pointerType: "mouse", isPrimary: true, button: 0, buttons: 1
      };
      const upInit = { ...downInit, buttons: 0 };
      for (const el of [rail.track, sliderRoot]) {
        if (!el) continue;
        el.dispatchEvent(new PointerEvent("pointerdown", downInit));
        el.dispatchEvent(new PointerEvent("pointermove", downInit));
        document.dispatchEvent(new PointerEvent("pointermove", downInit));
        el.dispatchEvent(new PointerEvent("pointerup", upInit));
        document.dispatchEvent(new PointerEvent("pointerup", upInit));
        el.dispatchEvent(new MouseEvent("mousedown", downInit));
        el.dispatchEvent(new MouseEvent("mouseup", upInit));
        el.dispatchEvent(new MouseEvent("click", upInit));
        if (readUiVerifiedSeconds() === target) break;
      }
    };

    const tryNativeRangeStep = async () => {
      try {
        try { sliderInput.focus({ preventScroll: true }); } catch (_) { try { sliderInput.focus(); } catch (__) {} }
        const curVal = num(sliderInput.value, readActualSeconds());
        if (Number.isFinite(curVal) && curVal !== target) {
          const steps = Math.round((target - curVal) / step);
          if (steps > 0 && typeof sliderInput.stepUp === "function") {
            sliderInput.stepUp(steps);
          } else if (steps < 0 && typeof sliderInput.stepDown === "function") {
            sliderInput.stepDown(Math.abs(steps));
          }
        }
        if (Number(sliderInput.value) !== target) {
          const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
          if (nativeSetter) nativeSetter.call(sliderInput, String(target));
          else sliderInput.value = String(target);
        }
        sliderInput.dispatchEvent(new Event("input", { bubbles: true, cancelable: true }));
        sliderInput.dispatchEvent(new Event("change", { bubbles: true, cancelable: true }));
        sliderInput.dispatchEvent(new Event("blur", { bubbles: true }));
        await delay(220);
        const verified = readUiVerifiedSeconds();
        if (verified === target) return true;
        // 若 Wiz UI 标签仍未变为目标值，把 input.value 恢复为 UI 真实秒数，防止污染后续校准
        if (Number.isFinite(verified) && Number(sliderInput.value) !== verified) {
          const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
          if (nativeSetter) nativeSetter.call(sliderInput, String(verified));
          else sliderInput.value = String(verified);
        }
      } catch (_) {}
      return false;
    };

    let rail = measureRail();
    const targetRatio = max > min ? (target - min) / (max - min) : 0;
    let aimX = rail.xMin + targetRatio * rail.span;

    for (let attempt = 1; attempt <= 5; attempt++) {
      const beforeSec = readActualSeconds();
      rail = measureRail();
      if (attempt === 1) {
        aimX = rail.xMin + targetRatio * rail.span;
      }
      console.log(`[Vids] 调整视频时长滑块: 当前=${beforeSec}s -> 目标=${target}s（范围 ${min}-${max}s, x=${Math.round(aimX)}, 尝试 ${attempt}/5）`);

      // 方式 1：页面内 PointerEvent 轨道点击
      try {
        dispatchTrackPointerClick(rail, aimX, rail.centerY);
        await delay(220);
      } catch (pErr) {
        console.warn("[Vids] 模拟点击时长滑块异常:", pErr);
      }

      let afterSec = readActualSeconds();
      if (afterSec === target) {
        console.log(`[Vids] ✅ 视频时长已精确设置为 ${target}s（标签=${labelEl()?.textContent || ""}）`);
        return target;
      }

      // 方式 2：只要尚未精确命中目标秒数，立即调用插件后台 chrome.debugger 真实硬件点击（兼容 GM3 Wiz setPointerCapture）
      try {
        const cx = Math.round(Math.max(rail.sRect.left + 1, Math.min(rail.sRect.right - 1, aimX)));
        const r = await sendToExtension("nativeClick", { x: cx, y: rail.centerY });
        if (r && r.ok) {
          await delay(260);
          afterSec = readActualSeconds();
          if (afterSec === target) {
            console.log(`[Vids] ✅ 通过原生硬件点击精确设置视频时长为 ${target}s（标签=${labelEl()?.textContent || ""}）`);
            return target;
          }
        } else if (await tryNativeRangeStep()) {
          // 方式 3：若 debugger 无法挂载（例如开启了 F12 控制台），通过 input[type="range"] 原生 stepUp/stepDown + Wiz change:ZCzObf 事件驱动
          console.log(`[Vids] ✅ 通过滑块原生步进事件精确设置视频时长为 ${target}s（标签=${labelEl()?.textContent || ""}）`);
          return target;
        }
      } catch (_) {}

      afterSec = readActualSeconds();
      if (afterSec === target) return target;

      // 闭环步进微调：根据实际落点秒数与目标秒数的差值按每格像素精确修正 aimX
      if (Number.isFinite(afterSec) && afterSec !== target && max > min) {
        const stepPx = rail.span / (max - min);
        aimX = aimX + (target - afterSec) * stepPx;
        aimX = Math.max(rail.sRect.left + 1, Math.min(rail.sRect.right - 1, aimX));
      }

      // 最后两轮兜底再试一次原生 range 步进
      if (attempt >= 4 && await tryNativeRangeStep()) {
        console.log(`[Vids] ✅ 通过滑块原生步进事件精确设置视频时长为 ${target}s`);
        return target;
      }
    }

    const finalSec = readActualSeconds();
    console.warn(`[Vids] ⚠️ 视频时长滑块调整结束：目标 ${target}s，当前显示 ${labelEl()?.textContent || finalSec + "s"}`);
    return finalSec;
  }

  async function syncVidsVideoSettings({ aspectRatio, resolution, duration }) {
    await ensureVidsPromptBoxExpanded();
    const settingsBtn = document.querySelector(
      "button.appsDocsAiGenerativeaiVideoUiSidebarWizVideogencreationviewMenubuttonsMenubuttonGenerationSettingsButton, " +
      "button[aria-label^='生成设置'], button[aria-label^='生成設定'], button[aria-label^='產生設定'], button[aria-label^='Generation settings' i]"
    );
    if (!settingsBtn) {
      console.warn("[Vids] 未找到 Vids 生成设置按钮，跳过设置同步");
      return;
    }

    const wantPortrait = !String(aspectRatio || "").includes("16_9") && !String(aspectRatio || "").includes("16:9");
    const targetAspectRe = wantPortrait
      ? /(竖屏|豎屏|直向|直式|9:16|Portrait)/i
      : /(横屏|橫屏|横向|橫向|橫式|16:9|Landscape)/i;
    const targetAspectLabel = wantPortrait ? "竖屏/直向(9:16)" : "横屏/橫向(16:9)";
    const targetResLabel = String(resolution || "").includes("360")
      ? "360p"
      : (String(resolution || "").includes("1080") ? "1080p" : "720p");
    // Omni 1.2 起 Vids 时长滑块范围为 3 - 15 秒（旧模型为 3 - 10 秒），实际范围以页面滑块的 min/max 为准
    let targetDuration = Math.min(15, Math.max(3, Math.round(Number(duration) || 8)));

    const ariaSummary = settingsBtn.getAttribute("aria-label") || "";
    const textSummary = (settingsBtn.textContent || "").replace(/\s+/g, "");
    const aspectAlreadyOk = targetAspectRe.test(ariaSummary) || targetAspectRe.test(textSummary);
    const resAlreadyOk = ariaSummary.includes(targetResLabel) || textSummary.includes(targetResLabel);
    const durRe = new RegExp(`(?:^|[^\\d.])${targetDuration}\\s*(?:秒|s|sec|seconds)(?:\\D|$)`, "i");
    const durAlreadyOk = durRe.test(ariaSummary) || durRe.test(textSummary);

    if (aspectAlreadyOk && resAlreadyOk && durAlreadyOk) {
      console.log(`[Vids] 当前生成设置 (${ariaSummary}) 已符合目标要求，无需打开设置菜单`);
      return;
    }

    console.log(`[Vids] 同步生成设置: 目标比例=${targetAspectLabel}, 分辨率=${targetResLabel}, 时长=${targetDuration}s (当前=${ariaSummary})`);
    simulateClick(settingsBtn);

    let popover = null;
    for (let w = 0; w < 12; w++) {
      await delay(100);
      const cand = document.querySelector(".appsDocsAiGenerativeaiVideoUiSidebarWizVideogencreationviewMenubuttonsMenubuttonPopoverContainer");
      if (cand && cand.offsetParent !== null && cand.getBoundingClientRect().width > 100) {
        popover = cand;
        break;
      }
    }
    await delay(220);

    if (popover) {
      // (a) 宽高比：横屏 / 竖屏（兼容简中/繁中/英文）
      const aspectBtns = Array.from(popover.querySelectorAll(
        ".appsDocsAiGenerativeaiVideoUiSidebarWizVideogencreationviewMenubuttonsMenubuttonAspectRatioButtonGroup button[role='radio'], button[role='radio']"
      ));
      const targetAspectBtn = aspectBtns.find(b => targetAspectRe.test(b.textContent || "") || targetAspectRe.test(b.getAttribute("aria-label") || ""));
      if (targetAspectBtn && targetAspectBtn.getAttribute("aria-checked") !== "true") {
        console.log(`[Vids] 切换宽高比 -> ${targetAspectLabel}`);
        simulateClick(targetAspectBtn);
        await delay(300);
      }

      // (b) 分辨率：720p / 1080p
      const resSection = popover.querySelector(".appsDocsAiGenerativeaiVideoUiSidebarWizVideogencreationviewMenubuttonsMenubuttonResolutionSection");
      if (resSection) {
        const resDropBtn = resSection.querySelector("button");
        if (resDropBtn && !(resDropBtn.textContent || "").includes(targetResLabel)) {
          simulateClick(resDropBtn);
          await delay(350);
          const menuItems = Array.from(document.querySelectorAll("li[role='menuitemradio'], [role='menuitemradio']"));
          const targetItem = menuItems.find(li => (li.textContent || "").includes(targetResLabel));
          if (targetItem) {
            console.log(`[Vids] 切换分辨率 -> ${targetResLabel}`);
            simulateClick(targetItem);
            await delay(400);
          }
        }
      }

      // (c) 视频时长滑块：按页面滑块真实的 min / max / step 计算并闭环校准（Omni 1.2 为 3 - 15 秒，旧模型 3 - 10 秒）
      const sliderInput = popover.querySelector("input.javascriptMaterialdesignGm3WizSlider-slider__input[type='range'], input[type='range']");
      if (sliderInput) {
        await setVidsDurationSlider(popover, sliderInput, targetDuration);
      }
    }

    // 选择完所有选项后，点击一下当前选项卡（如“添加动画”）将选项面板取消关闭，防止遮挡后续上传图片区域
    await dismissVidsSettingsPopover(settingsBtn, true);
    const finalAria = settingsBtn.getAttribute("aria-label") || (settingsBtn.textContent || "").trim();
    console.log(`[Vids] 生成设置同步完成，当前摘要: ${finalAria}`);
  }

  async function dismissVidsSettingsPopover(settingsBtn = null, forceClickTab = false) {
    const isPopoverVisible = () => {
      const pop = document.querySelector(".appsDocsAiGenerativeaiVideoUiSidebarWizVideogencreationviewMenubuttonsMenubuttonPopoverContainer");
      if (!pop || pop.offsetParent === null) return false;
      const r = pop.getBoundingClientRect();
      return r.width > 10 && r.height > 10;
    };

    if (!forceClickTab && !isPopoverVisible()) {
      return;
    }

    const findActiveVidsTab = () => {
      const animateRe = /(添加动画|加入動畫|新增動畫|加上動畫|動畫|动画|Animate|Add animation|Image)/i;
      const tabs = Array.from(document.querySelectorAll(
        'button.collapsiblePromptBoxTabButton[role="tab"], button.collapsiblePromptBoxTabButton, .collapsiblePromptBoxContainerWithTabs button[role="tab"]'
      ));
      return tabs.find(b => b.getAttribute("aria-selected") === "true") ||
             tabs.find(b => animateRe.test(b.textContent || "") || animateRe.test(b.getAttribute("aria-label") || "")) ||
             (tabs.length >= 2 ? tabs[1] : tabs[0]) ||
             null;
    };

    // 点击当前选项卡（如“添加动画”）以取消/收起选项面板
    const activeTab = findActiveVidsTab();
    if (activeTab) {
      console.log("[Vids] 点击选项卡以关闭生成设置选项面板，防止遮挡图片上传区域...");
      simulateClick(activeTab);
      await delay(300);
    }

    // 若选项面板仍未关闭，再次点击选项卡或设置按钮并发送 Escape 保底关闭
    if (isPopoverVisible()) {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
      if (activeTab) {
        simulateClick(activeTab);
      } else if (settingsBtn) {
        simulateClick(settingsBtn);
      }
      await delay(300);
    }

    if (isPopoverVisible() && settingsBtn) {
      simulateClick(settingsBtn);
      await delay(250);
    }

    await ensureVidsPromptBoxExpanded();
  }

  function isVidsElTrulyVisible(el) {
    if (!el) return false;
    try {
      if (el.offsetParent === null) return false;
      const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
      if (cs && (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) === 0)) {
        return false;
      }
      if (typeof el.getBoundingClientRect === "function") {
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) return false;
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  function getVidsActivePromptScope() {
    return (
      document.querySelector(
        ".collapsiblePromptBoxContainerWithTabs, " +
        ".appsDocsAiGenerativeaiVideoUiSidebarWizVideogencreationviewContainer, " +
        ".appsDocsAiGenerativeaiVideoUiSidebarWizVideogensidebarSidebarContent"
      ) || document
    );
  }

  function inspectVidsImageUploadState() {
    const scope = getVidsActivePromptScope();
    const imgCandidates = Array.from(
      scope.querySelectorAll("img.inputPreviewItemPreview, .inputPreviewItemPreviewContainer img, .videoGenCreationViewFileInputsContainerV2 img")
    );
    let img = null;
    for (const cand of imgCandidates) {
      if (!cand || cand.offsetParent === null) continue;
      if (typeof cand.getBoundingClientRect === "function") {
        const r = cand.getBoundingClientRect();
        if (r.width < 16 || r.height < 16) continue;
      }
      img = cand;
      break;
    }

    const fileBox = scope.querySelector(".videoGenCreationViewFileInputsContainerV2") || scope;
    const itemContainer = img
      ? (img.closest(".inputPreviewItemContainer, .inputPreviewItemPreviewContainer, .videoGenCreationViewFileInputsContainerV2") || fileBox)
      : fileBox;

    const src = img ? String(img.getAttribute("src") || img.src || "").trim() : "";
    const decoded = !!(img && img.complete && img.naturalWidth > 0 && img.naturalHeight > 0);
    let opacity = 1;
    if (img && typeof getComputedStyle === "function") {
      try {
        const opVal = parseFloat(getComputedStyle(img).opacity);
        if (Number.isFinite(opVal)) opacity = opVal;
      } catch (_) {}
    }

    const loadingSel =
      '[role="progressbar"], [aria-busy="true"], mat-spinner, mat-progress-spinner, mat-progress-bar, ' +
      '[class*="spinner" i], [class*="progress" i], [class*="loading" i], [class*="uploading" i], ' +
      '[class*="pending" i], [class*="shimmer" i]';
    const errorSel =
      '[class*="error" i], [class*="failed" i], .docs-icon-warning-24, ' +
      '[aria-label*="失败"], [aria-label*="失敗"], [aria-label*="failed" i], ' +
      '[aria-label*="retry" i], [aria-label*="重试"], [aria-label*="重試"]';
    const removeSel =
      'button.removeInputButtonButton, .removeInputButtonContainer button, ' +
      'button[aria-label="移除图片"], button[aria-label="移除圖片"], button[aria-label="移除圖像"], button[aria-label*="Remove" i]';

    const loading = Array.from(itemContainer.querySelectorAll(loadingSel)).some(isVidsElTrulyVisible);
    const hasError = Array.from(itemContainer.querySelectorAll(errorSel)).some(isVidsElTrulyVisible);
    const removeBtn = itemContainer.querySelector(removeSel) || scope.querySelector(removeSel);
    const hasRemoveBtn = !!(
      removeBtn &&
      isVidsElTrulyVisible(removeBtn) &&
      !removeBtn.disabled &&
      removeBtn.getAttribute("aria-disabled") !== "true"
    );

    const hasElement = !!img;
    const ready = hasElement && src.length > 10 && decoded && !loading && !hasError && opacity >= 0.75;
    return {
      hasElement,
      srcLen: src.length,
      decoded,
      naturalWidth: img ? (Number(img.naturalWidth) || 0) : 0,
      naturalHeight: img ? (Number(img.naturalHeight) || 0) : 0,
      opacity,
      loading,
      hasError,
      hasRemoveBtn,
      ready,
    };
  }

  function hasVidsUploadedImagePreview() {
    return inspectVidsImageUploadState().ready;
  }

  async function waitForVidsImageReady(imgName, { timeoutMs = 25000, stableTicks = 3, tickMs = 500 } = {}) {
    const startAt = Date.now();
    let stableCount = 0;
    let lastLogAt = 0;
    let lastState = inspectVidsImageUploadState();

    while (Date.now() - startAt < timeoutMs) {
      if (isStopRequested) return { ok: false, reason: "stopped", state: lastState };
      lastState = inspectVidsImageUploadState();
      if (lastState.hasError) {
        return { ok: false, reason: "upload_error", state: lastState };
      }
      if (lastState.ready) {
        stableCount++;
        if (stableCount >= stableTicks) {
          return { ok: true, reason: "ready", state: lastState };
        }
      } else {
        stableCount = 0;
        const now = Date.now();
        if (now - lastLogAt >= 3000) {
          lastLogAt = now;
          const elapsedS = Math.round((now - startAt) / 1000);
          console.log(
            `[Vids] ⏳ 等待图片上传与加载完成 (${elapsedS}s): ${imgName} | ` +
            `el=${lastState.hasElement} decoded=${lastState.decoded}(${lastState.naturalWidth}x${lastState.naturalHeight}) ` +
            `loading=${lastState.loading} opacity=${lastState.opacity.toFixed(2)} removeBtn=${lastState.hasRemoveBtn}`
          );
        }
      }
      await delay(tickMs);
    }

    lastState = inspectVidsImageUploadState();
    const reason = lastState.hasError
      ? "upload_error"
      : (lastState.loading
          ? "upload_loading_timeout"
          : (lastState.hasElement ? "image_not_decoded_timeout" : "no_preview_timeout"));
    return { ok: false, reason, state: lastState };
  }

  function getVidsDropTargetPoint() {
    const candidates = [
      document.querySelector(".videoGenCreationViewFileInputsContainerV2"),
      document.querySelector(".promptTextAreaPromptRichTextInput"),
      document.querySelector(".collapsiblePromptBoxTabPanelContent"),
      document.querySelector(".collapsiblePromptBoxContainerWithTabs")
    ].filter(Boolean);

    for (const el of candidates) {
      const r = el.getBoundingClientRect();
      if (r.width > 50 && r.height > 20 && r.top >= 0 && r.bottom <= window.innerHeight) {
        return {
          x: Math.round(r.left + r.width / 2),
          y: Math.round(r.top + Math.min(r.height / 2, 48))
        };
      }
    }
    return { x: Math.round(window.innerWidth - 200), y: Math.round(window.innerHeight - 220) };
  }

  async function getStableVidsDropTargetPoint() {
    let pt1 = getVidsDropTargetPoint();
    for (let i = 0; i < 4; i++) {
      await delay(150);
      const pt2 = getVidsDropTargetPoint();
      if (Math.abs(pt1.x - pt2.x) <= 4 && Math.abs(pt1.y - pt2.y) <= 4) {
        return pt2;
      }
      pt1 = pt2;
    }
    return pt1;
  }

  async function clearVidsBrokenImagePreview() {
    const scope = getVidsActivePromptScope();
    const removeSel =
      'button.removeInputButtonButton, .removeInputButtonContainer button, ' +
      'button[aria-label="移除图片"], button[aria-label="移除圖片"], button[aria-label="移除圖像"], button[aria-label*="Remove" i]';
    const removeBtn = scope.querySelector(removeSel) || document.querySelector(removeSel);
    if (removeBtn && isVidsElTrulyVisible(removeBtn)) {
      console.log("[Vids] 清理未完成/失败的图片预览以便重新上传...");
      simulateClick(removeBtn);
      await delay(500);
    }
  }

  async function uploadSingleImageToVids(task) {
    const localPath = String(task.image?.localImagePath || task.local_image_path || "").trim();
    const imgSrc = String(task.image?.src || "").trim();
    const imgName = task.image?.displayName || getFilenameFromPath(localPath) || "image.png";

    if (!localPath && !imgSrc) {
      console.log("[Vids] 当前任务未指定图片，跳过图片上传");
      return true;
    }

    await ensureVidsPromptBoxExpanded();
    // 上传图片前确保生成设置选项面板已通过点击选项卡关闭，避免遮挡上传区域
    await dismissVidsSettingsPopover();

    // 策略 1：使用后台 Chrome Debugger 原生文件拖放 (Input.dispatchDragEvent) 把本地路径图片直接拖入 Vids 提示词框
    // 强制 force: true，避免相邻任务复用同名图片时被 background.js 15 秒去重逻辑静默跳过！
    if (localPath && /^([a-zA-Z]:[\\/]|\/|\\\\)/.test(localPath)) {
      for (let attempt = 0; attempt < 3; attempt++) {
        if (isStopRequested) return false;
        if (attempt > 0) {
          await clearVidsBrokenImagePreview();
        }
        const pt = await getStableVidsDropTargetPoint();
        console.log(`[Vids] 正在通过原生拖放上传本地图片 (尝试 ${attempt + 1}/3) @(${pt.x}, ${pt.y}): ${localPath}`);
        setOverlayHiddenForUpload(true);
        await delay(150);
        let res = null;
        try {
          res = await sendToExtension("nativeFileDrag", { paths: [localPath], x: pt.x, y: pt.y, force: true });
        } finally {
          setOverlayHiddenForUpload(false);
        }

        if (res && res.ok !== false && !res.error) {
          if (res.dedup === true) {
            console.warn(`[Vids] ⚠️ nativeFileDrag 返回 dedup=true，未实际拖放，准备重试 (${attempt + 1}/3)...`);
            continue;
          }
          const readyRes = await waitForVidsImageReady(imgName, { timeoutMs: 25000, stableTicks: 3, tickMs: 500 });
          if (readyRes.ok) {
            const st = readyRes.state;
            console.log(
              `[Vids] ✅ 本地图片上传并加载就绪: ${imgName} (${st.naturalWidth}x${st.naturalHeight}, removeBtn=${st.hasRemoveBtn})`
            );
            await delay(400);
            return true;
          }
          const st = readyRes.state || {};
          console.warn(
            `[Vids] ⚠️ 原生拖放后图片未就绪 (尝试 ${attempt + 1}/3, reason=${readyRes.reason}): ` +
            `el=${st.hasElement} decoded=${st.decoded}(${st.naturalWidth}x${st.naturalHeight}) loading=${st.loading} error=${st.hasError} opacity=${st.opacity}`
          );
          if (readyRes.reason === "stopped") return false;
          if (readyRes.reason === "upload_error" || readyRes.reason === "upload_loading_timeout") {
            await clearVidsBrokenImagePreview();
          }
        } else {
          console.warn("[Vids] 原生文件拖放返回异常:", res?.error);
          if (res?.code === "DEBUGGER_OCCUPIED" || res?.code === "DEBUGGER_UNSUPPORTED") break;
        }
      }
    }

    // 策略 2：零 debugger 备用通道（通过任务内嵌 src / 桌面端 WebSocket / 后台 file:// 读取 File 后走文件控件或 Paste/Drop 注入）
    try {
      await clearVidsBrokenImagePreview();
      let file = await loadLocalImageAsFile(localPath, imgName, imgSrc);
      if (!file && imgSrc && /^https?:\/\//i.test(imgSrc)) {
        const resp = await fetch(imgSrc);
        const blob = await resp.blob();
        file = new File([blob], imgName, { type: blob.type || "image/png" });
      }
      if (file) {
        console.log("[Vids] 尝试通过备用通道 (File Input / Paste / Drop) 注入图片数据...");
        const fbRes = await tryUploadFilesViaPageInput([{
          path: localPath || imgName,
          name: imgName,
          asset: { src: imgSrc }
        }]).catch(() => null);
        if (!fbRes || !fbRes.ok || !hasVidsUploadedImagePreview()) {
          const dt = new DataTransfer();
          dt.items.add(file);
          const editor = document.querySelector("div.promptTextAreaPromptRichTextInputInternal[contenteditable='true']") ||
                         document.querySelector(".promptTextAreaPromptRichTextInput");
          if (editor) {
            editor.focus();
            editor.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt }));
            editor.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }));
          }
        }
        const fbReady = await waitForVidsImageReady(imgName, { timeoutMs: 25000, stableTicks: 3, tickMs: 500 });
        if (fbReady.ok) {
          const st = fbReady.state;
          console.log(
            `[Vids] ✅ 备用通道图片上传并加载就绪: ${imgName} (${st.naturalWidth}x${st.naturalHeight}, removeBtn=${st.hasRemoveBtn})`
          );
          await delay(400);
          return true;
        }
        const st = fbReady.state || {};
        console.warn(
          `[Vids] ⚠️ 备用通道图片仍未就绪 (reason=${fbReady.reason}): ` +
          `el=${st.hasElement} decoded=${st.decoded}(${st.naturalWidth}x${st.naturalHeight}) loading=${st.loading} error=${st.hasError}`
        );
      }
    } catch (e) {
      console.warn("[Vids] 备用通道注入图片失败:", e);
    }

    const finalSt = inspectVidsImageUploadState();
    console.error(
      `[Vids] ❌ 图片最终未能上传就绪: ${imgName} | ` +
      `el=${finalSt.hasElement} decoded=${finalSt.decoded} loading=${finalSt.loading} error=${finalSt.hasError} opacity=${finalSt.opacity}`
    );
    return finalSt.ready;
  }

  function makeVidsImageNotReadyError(message) {
    const err = new Error(message);
    err.code = "VIDS_IMAGE_NOT_READY";
    return err;
  }

  async function fillVidsPromptAndSubmit(finalPrompt, opts = {}) {
    const requireImage = !!(opts && opts.requireImage);
    finalPrompt = String(finalPrompt || "").replace(/\r\n?/g, "\n");
    await ensureVidsPromptBoxExpanded();
    // 提交前确保生成设置选项面板已通过点击选项卡关闭
    await dismissVidsSettingsPopover();
    const editor = document.querySelector("div.promptTextAreaPromptRichTextInputInternal[contenteditable='true']") ||
                   document.querySelector("[jsname='ZeIRi'][role='textbox']");
    if (!editor) {
      throw new Error("未找到 Google Vids 提示词输入框，请确认右侧 [AI 视频片段] 侧边栏已打开");
    }

    if (requireImage) {
      const preImgSt = inspectVidsImageUploadState();
      if (preImgSt.hasError || !preImgSt.hasElement) {
        throw makeVidsImageNotReadyError("提交前检测到图片已消失或上传失败，已拦截无图生成");
      }
    }

    editor.focus();
    simulateClick(editor);
    await delay(150);

    let injected = false;
    try {
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(editor);
      sel.removeAllRanges();
      sel.addRange(range);
      injected = document.execCommand("insertText", false, finalPrompt);
    } catch (e) {
      console.warn("[Vids] execCommand 注入提示词异常:", e);
    }

    if (!injected || (editor.textContent || "").replace(/\s+/g, "") !== finalPrompt.replace(/\s+/g, "")) {
      editor.textContent = finalPrompt;
    }
    editor.classList.remove("promptTextAreaPromptRichTextInputInternalIsEmpty");

    editor.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, inputType: "insertText", data: finalPrompt }));
    editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: finalPrompt }));
    editor.dispatchEvent(new KeyboardEvent("keyup", { key: " ", code: "Space", bubbles: true }));
    editor.dispatchEvent(new Event("change", { bubbles: true }));
    await delay(400);

    // 等待生成按钮可用并点击（兼容简中/繁中/英文，严格排除顶部 Tab 按钮如「建立」）
    const findGenBtn = () => {
      const byClass = document.querySelector(
        "button.collapsiblePromptBoxGenerateButton, " +
        "button[data-idom-class*='collapsiblePromptBoxGenerateButton'], " +
        ".promptTextAreaMenuBarRightActions button.collapsiblePromptBoxGenerateButton, " +
        ".promptTextAreaMenuBarRightActions button:not(.promptTextAreaMenuBarClearLabel)"
      );
      if (byClass) return byClass;

      const touchDiv = document.querySelector(
        "button.collapsiblePromptBoxGenerateButton .javascriptMaterialdesignGm3WizIconButtonFilled-icon-button__touch, " +
        ".promptTextAreaMenuBarRightActions .javascriptMaterialdesignGm3WizIconButtonFilled-icon-button__touch, " +
        ".promptTextAreaMenuBarV2Container .javascriptMaterialdesignGm3WizIconButtonFilled-icon-button__touch"
      );
      if (touchDiv) {
        const parentBtn = touchDiv.closest("button");
        if (parentBtn) return parentBtn;
      }

      const candidates = Array.from(document.querySelectorAll(
        "button[aria-label='生成'], button[aria-label='產生'], button[aria-label='傳送'], button[aria-label='发送'], button[aria-label='Generate' i]"
      ));
      return candidates.find(b =>
        b.getAttribute("role") !== "tab" &&
        !b.classList.contains("collapsiblePromptBoxTabButton") &&
        !b.closest("[role='tablist']")
      ) || null;
    };

    const maxBtnWaitTicks = requireImage ? 40 : 20;
    const btnTickMs = requireImage ? 500 : 350;
    let genBtn = null;
    for (let i = 0; i < maxBtnWaitTicks; i++) {
      if (isStopRequested) throw new Error("用户已停止任务");
      if (requireImage) {
        const imgSt = inspectVidsImageUploadState();
        if (imgSt.hasError || !imgSt.hasElement) {
          throw makeVidsImageNotReadyError("提交前检测到图片已消失或上传失败，已拦截无图生成");
        }
        if (imgSt.loading || !imgSt.ready) {
          genBtn = null;
          await delay(btnTickMs);
          continue;
        }
      }
      genBtn = findGenBtn();
      if (genBtn && !genBtn.disabled && !genBtn.hasAttribute("disabled") && genBtn.getAttribute("aria-disabled") !== "true") {
        break;
      }
      if (editor) {
        editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: finalPrompt }));
      }
      genBtn = null;
      await delay(btnTickMs);
    }

    if (!genBtn) {
      if (requireImage) {
        throw makeVidsImageNotReadyError("图片上传未完成或生成按钮仍不可用，已拦截无图生成");
      }
      genBtn = findGenBtn();
      if (!genBtn) throw new Error("未找到 Google Vids [生成] 按钮");
      genBtn.removeAttribute("disabled");
      genBtn.disabled = false;
      genBtn.setAttribute("aria-disabled", "false");
    }

    if (requireImage && !inspectVidsImageUploadState().ready) {
      throw makeVidsImageNotReadyError("点击生成前图片状态未就绪，已拦截无图生成");
    }

    const touchTarget = genBtn.querySelector(".javascriptMaterialdesignGm3WizIconButtonFilled-icon-button__touch") || genBtn;
    console.log("[Vids] 🚀 点击 [生成] 按钮提交当前任务...", { genBtn, touchTarget, requireImage });
    const rect = touchTarget.getBoundingClientRect();
    const cx = rect.width > 0 ? Math.round(rect.left + rect.width / 2) : 0;
    const cy = rect.height > 0 ? Math.round(rect.top + rect.height / 2) : 0;
    try {
      if (typeof PointerEvent !== "undefined") {
        touchTarget.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 1 }));
        touchTarget.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 0 }));
      }
      touchTarget.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
      touchTarget.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 0 }));
    } catch (_) {}
    if (typeof touchTarget.click === "function") {
      touchTarget.click();
    } else {
      genBtn.click();
    }
    await delay(450);

    // 保底 1：若 450ms 后按钮仍处于可用未提交状态且提示词框仍展开，直接在 button 本体上补发一次点击
    let stillBtn = findGenBtn();
    let stillExpanded = document.querySelector(".collapsiblePromptBoxContainerWithTabsExpanded");
    if (stillBtn && stillExpanded && !stillBtn.disabled && !stillBtn.hasAttribute("disabled") && stillBtn.getAttribute("aria-disabled") !== "true") {
      if (requireImage && !inspectVidsImageUploadState().ready) {
        throw makeVidsImageNotReadyError("补发点击前检测到图片状态未就绪，已拦截无图生成");
      }
      console.log("[Vids] 🔁 检测到 touch 层点击后按钮仍未进入提交态，在 button 本体补发 click...");
      stillBtn.click();
      await delay(450);
    }

    // 保底 2：若仍未提交，调用后台 chrome.debugger 发出真实硬件鼠标点击 (isTrusted=true)
    stillBtn = findGenBtn();
    stillExpanded = document.querySelector(".collapsiblePromptBoxContainerWithTabsExpanded");
    if (stillBtn && stillExpanded && !stillBtn.disabled && !stillBtn.hasAttribute("disabled") && stillBtn.getAttribute("aria-disabled") !== "true" && cx > 0 && cy > 0) {
      if (requireImage && !inspectVidsImageUploadState().ready) {
        throw makeVidsImageNotReadyError("原生点击前检测到图片状态未就绪，已拦截无图生成");
      }
      console.log(`[Vids] 🖱️ 启用内核级硬件点击 (nativeClick) 提交 @(${cx}, ${cy})...`);
      try {
        await sendToExtension("nativeClick", { x: cx, y: cy });
      } catch (_) {}
      await delay(400);
    }
  }

  const VIDS_QUOTA_EXHAUSTED_RE = new RegExp(
    [
      // 简体中文 (含官方精确文案: "您在 Vids 中生成视频的次数已达到限额。")
      "在\\s*Vids\\s*中生成视频的次数已达(?:到)?(?:限额|上限)",
      "生成视频的次数已达(?:到)?(?:限额|上限)",
      "视频生成(?:次数|额度|配额)?已达(?:到)?(?:限额|上限)",
      "(?:生成|创建)次数已达(?:到)?(?:限额|上限)",
      "(?:已达(?:到)?|超出|超过)(?:了)?[^。\\n]{0,12}(?:视频生成|生成视频)?(?:限额|上限|配额|额度)",
      "(?:视频)?(?:额度|配额|次数)已(?:用完|用尽|耗尽|满)",
      // 繁體中文
      "在\\s*Vids\\s*中(?:產生|生成)影片的次數已達(?:到)?(?:上限|限額)",
      "(?:產生|生成)影片的次數已達(?:到)?(?:上限|限額)",
      "影片(?:產生|生成)(?:次數|額度|配額)?已達(?:到)?(?:上限|限額)",
      "(?:產生|生成|建立)次數已達(?:到)?(?:上限|限額)",
      "(?:已達(?:到)?|超出|超過)(?:了)?[^。\\n]{0,12}(?:限額|上限|配額|額度)",
      "(?:影片)?(?:額度|配額|次數)已(?:用完|用盡|耗盡|滿)",
      // English
      "reached\\s+(?:your|the)\\s+(?:video\\s+generation\\s+|monthly\\s+|daily\\s+)?limit",
      "limit\\s+(?:for|on)\\s+(?:generating|creating)\\s+videos",
      "video\\s+generation\\s+limit",
      "out\\s+of\\s+(?:video\\s+)?(?:generations?|quota|credits?)",
      "quota\\s+(?:has\\s+been\\s+)?(?:reached|exceeded|exhausted)",
      "maximum\\s+number\\s+of\\s+videos",
      "no\\s+(?:more\\s+)?video\\s+generations?\\s+(?:left|remaining)",
      // 한국어 (Korean)
      "(?:동영상|비디오)\\s*생성\\s*(?:횟수\\s*)?한도에\\s*도달",
      "Vids에서\\s*(?:동영상|비디오)를?\\s*생성할\\s*수\\s*있는\\s*(?:횟수|한도)",
      "생성\\s*한도에\\s*도달",
      "한도에\\s*도달했",
      "한도를\\s*초과했",
      "최대\\s*(?:동영상\\s*|비디오\\s*)?생성\\s*횟수에\\s*도달",
      "(?:동영상|비디오)?\\s*생성\\s*횟수\\s*제한에\\s*도달",
      "할당량(?:이|을)?\\s*(?:초과|소진|모두\\s*사용)",
      // 日本語 / Español / Português
      "動画の?生成(?:回数)?の?上限に達しました",
      "生成上限に達しました",
      "alcanzado\\s+el\\s+l[ií]mite",
      "atingiu\\s+o\\s+limite"
    ].join("|"),
    "i"
  );

  function isVidsQuotaExhaustedMessage(text) {
    const raw = String(text || "").trim();
    if (!raw) return false;
    return VIDS_QUOTA_EXHAUSTED_RE.test(raw);
  }

  async function runVidsBatch(singleRowIndex = null) {
    state.isSuspended = false;
    state._vidsQuotaExhaustedReason = "";
    let vidsQuotaExhaustedReason = "";
    enableTabKeepAlive();

    const validTasks = state.tasks.filter(t => getTaskPromptEntries(t).length > 0);
    if (!validTasks.length) {
      disableTabKeepAlive();
      alert("无可执行生成任务！(任务列表为空或提示词未填)");
      return;
    }

    if (isStopRequested) {
      disableTabKeepAlive();
      return;
    }
    state.isRunning = true;
    document.getElementById("btn-start-batch")?.style.setProperty("display", "none", "important");
    document.getElementById("btn-stop-batch")?.style.setProperty("display", "inline-flex", "important");

    // 在 Vids 模式下自动收起全屏面板遮罩，方便右侧侧边栏交互与实时查看生成过程
    closePanel();

    const isSingle = singleRowIndex !== null && typeof singleRowIndex === "number";
    showToast(isSingle ? `🎬 [Vids] 开始执行单项任务 #${singleRowIndex + 1}...` : `🎬 [Vids] 开始逐个任务生成队列 (共 ${state.tasks.length} 项)...`, 4000);

    // 1. 打开右侧 AI 视频片段侧边栏并切换到“添加动画”
    await ensureVidsSidebarAndAnimateTab();

    // 防御性游标校准（与 Flow 模式对齐）：若断点索引越界、全部为新导入待跑任务、或当前索引之后已无待跑项但前面有未完成项，强制回到首个未完成行
    if (!isSingle) {
      const hasPendingAtOrAfter = (fromIdx) => {
        for (let i = Math.max(0, fromIdx); i < state.tasks.length; i++) {
          const t = state.tasks[i];
          const entries = getTaskPromptEntries(t);
          if (!entries.length) continue;
          for (let j = 0; j < entries.length; j++) {
            if (t.status?.[j] !== "success" && !(Array.isArray(t.downloaded) && t.downloaded[j])) {
              return true;
            }
          }
        }
        return false;
      };
      const allFreshPending = state.tasks.length > 0 && state.tasks.every(t =>
        (t.status || []).every(s => s === "pending") && !(t.downloaded || []).some(Boolean)
      );
      const curIdx = Number(state.currentIndex) || 0;
      if (curIdx >= state.tasks.length || allFreshPending || (!hasPendingAtOrAfter(curIdx) && hasPendingAtOrAfter(0))) {
        state.currentIndex = 0;
        state.currentLineIndex = 0;
      }
    }

    const startRow = isSingle ? singleRowIndex : (state.currentIndex || 0);
    const endRow = isSingle ? (singleRowIndex + 1) : state.tasks.length;

    for (let rIdx = startRow; rIdx < endRow; rIdx++) {
      state.currentIndex = rIdx;
      await saveState();

      const task = state.tasks[rIdx];
      const lines = getTaskPromptEntries(task);
      if (!lines.length) continue;
      if (!task.image) task.image = { displayName: `任务_${rIdx + 1}`, primaryMediaKey: "" };

      // 严禁按换行符拆分多任务：无论 Flow 还是 Google Vids，一条任务始终只执行 1 次完整提示词
      state.currentLineIndex = 0;
      const lIdx = 0;
      await saveState();

      if (isStopRequested) {
        showToast("🎬 用户中断了 Vids 批量任务！");
        onBatchFinished();
        return;
      }

      if (task.status[lIdx] === "success" || (Array.isArray(task.downloaded) && task.downloaded[lIdx])) {
        continue;
      }

      const lineText = lines[lIdx];
      const duration = normalizeDuration(task.duration, calculateDuration(lineText));
      const preset = state.presets.find(p => p.name === task.preset);
      const parsedPreset = parsePreset(preset?.content);
      const finalPrompt = `${parsedPreset.before || ""}\n${lineText || ""}\n${parsedPreset.after || ""}`.replace(/\r\n?/g, "\n").trim();

      const targetDownloadPath = resolveDownloadPath(task.download_path, {
        image: task.image,
        rowIndex: rIdx,
        lineIndex: lIdx
      });

      updateLineStatus(rIdx, lIdx, "pending", "正在展开并清空 Vids 输入框...");
      showToast(`🎬 [Vids ${rIdx + 1}/${state.tasks.length}] 准备任务: ${task.image?.displayName || `#${rIdx + 1}`}`, 3500);

      // Step A: 确保侧边栏与“添加动画”标签页打开，点击“展开”并点击“清除”
      await ensureVidsSidebarAndAnimateTab();
      await expandAndClearVidsPromptBox();

      // Step B: 同步生成设置 (宽高比、分辨率、时长 3-10s)
      try {
        await syncVidsVideoSettings({
          aspectRatio: task.aspectRatio || state.settings.aspectRatio,
          resolution: task.resolution || state.settings.resolution,
          duration: duration
        });
      } catch (settErr) {
        console.warn("[Vids] 同步生成设置提示:", settErr);
      }

      // Step C: 上传当前任务的单张图片（强制校验解码完成且无加载指示器/错误状态）
      const taskNeedsImage = !!(task.image && (task.image.localImagePath || task.local_image_path || task.image.src));
      if (taskNeedsImage) {
        updateLineStatus(rIdx, lIdx, "pending", `正在上传并等待图片加载: ${task.image.displayName || ""}...`);
        showToast(`📤 [Vids ${rIdx + 1}/${state.tasks.length}] 正在上传图片: ${task.image.displayName || ""}`, 3500);
        const upOk = await uploadSingleImageToVids(task);
        if (!upOk) {
          updateLineStatus(rIdx, lIdx, "failed", "图片上传到 Vids 失败或加载超时，已拦截无图生成");
          showToast(`❌ [Vids ${rIdx + 1}/${state.tasks.length}] 图片未加载成功，已跳过本项（不发送无图文字）`, 5000);
          continue;
        }
      }

      // Step D: 拍摄提交前已有视频与错误卡片快照
      const existingGenIds = new Set(
        Array.from(document.querySelectorAll("[data-generation-id]"))
          .map(el => el.getAttribute("data-generation-id"))
          .filter(Boolean)
      );
      const existingVideoUrls = new Set(
        Array.from(document.querySelectorAll(".appsDocsAiGenerativeaiVideoUiSidebarWizVideogenerationthumbnailsContainer video, video"))
          .map(v => (v.getAttribute("src") || v.currentSrc || v.src || "").trim().replace(/&amp;/g, "&"))
          .filter(Boolean)
      );
      const existingFailedEls = new Set(
        Array.from(document.querySelectorAll(".appsDocsAiGenerativeaiVideoUiSidebarWizFailedvideogenerationthumbnailContainer"))
      );
      const existingErrorMsgEls = new Set(
        Array.from(document.querySelectorAll(".appsDocsAiGenerativeaiVideoUiSidebarWizFailedvideogenerationthumbnailErrorMessage"))
      );
      const existingAlertTexts = new Set(
        Array.from(document.querySelectorAll('[role="alert"], [role="dialog"]'))
          .filter(el => {
            try { return el.offsetParent !== null; } catch (_) { return true; }
          })
          .map(el => String(el.textContent || "").trim())
          .filter(Boolean)
      );

      // Step E: 输入提示词并点击“生成”
      const submissionId = crypto.randomUUID();
      task.taskId = task.taskId || crypto.randomUUID();
      task.mediaBindings = task.mediaBindings || [];
      task.downloadIds = task.downloadIds || [];
      task.downloadIds[lIdx] = null;
      task.videoUrls = task.videoUrls || [];
      task.videoUrls[lIdx] = null;
      task.mediaBindings[lIdx] = {
        schema: 2,
        submissionId,
        taskId: task.taskId,
        mediaIds: [],
        readyIds: [],
        downloadPath: targetDownloadPath
      };
      await saveState();

      try {
        updateLineStatus(rIdx, lIdx, "generating", "正在填入提示词并点击生成...");
        try {
          await fillVidsPromptAndSubmit(finalPrompt, { requireImage: taskNeedsImage });
        } catch (firstErr) {
          if (taskNeedsImage && firstErr && firstErr.code === "VIDS_IMAGE_NOT_READY") {
            console.warn(`[Vids] 🔁 ${firstErr.message}，自动清空并重新上传图片重试 1 次...`);
            updateLineStatus(rIdx, lIdx, "pending", "图片未就绪，正在清空并重新上传重试...");
            await expandAndClearVidsPromptBox();
            const retryUpOk = await uploadSingleImageToVids(task);
            if (!retryUpOk) {
              throw makeVidsImageNotReadyError("图片未加载成功，已拦截无图提交，绝不空跑");
            }
            await fillVidsPromptAndSubmit(finalPrompt, { requireImage: true });
          } else {
            throw firstErr;
          }
        }
        updateLineStatus(rIdx, lIdx, "generating", "已提交到 Google Vids，等待视频生成完成...");
        showToast(`🚀 [Vids ${rIdx + 1}/${state.tasks.length}] 已提交生成，正在等待视频渲染完成...`, 4000);
      } catch (subErr) {
        console.error("[Vids] 提交任务失败:", subErr);
        const failMsg = (subErr && subErr.code === "VIDS_IMAGE_NOT_READY")
          ? "图片未加载成功，已拦截无图提交，绝不空跑"
          : `提交失败: ${subErr.message}`;
        updateLineStatus(rIdx, lIdx, "failed", failMsg);
        continue;
      }

      // Step F: 轮询等待新视频出现并下载完成
      const maxWaitSec = Math.max(180, Number(state.settings.maxWaitTime) || 360);
      const waitStartTime = Date.now();
      let isTaskCompleted = false;
      let downloadTriggered = false;

      while ((Date.now() - waitStartTime) / 1000 < maxWaitSec) {
        if (isStopRequested) break;
        const waitedSec = Math.round((Date.now() - waitStartTime) / 1000);

        // 1. 检查是否已有下载任务完成
        if (task.downloadIds?.[lIdx] && !task.downloaded[lIdx]) {
          const dlState = await sendToExtension("getDownloadStatus", { downloadId: task.downloadIds[lIdx] });
          if (dlState?.state === "complete") {
            task.downloaded[lIdx] = true;
            updateLineStatus(rIdx, lIdx, "success", `自动下载成功: ${targetDownloadPath}`);
            isTaskCompleted = true;
            break;
          } else if (dlState?.state === "interrupted") {
            updateLineStatus(rIdx, lIdx, "failed", `下载中断: ${dlState.error || "未知原因"}`);
            break;
          }
        }

        if (task.status[lIdx] === "success" && task.downloaded?.[lIdx]) {
          isTaskCompleted = true;
          break;
        }
        if (task.status[lIdx] === "failed") {
          break;
        }

        // 2. 检查是否新增了生成失败提示卡片（如违反条款拦截 / 额度上限提示）
        if (!downloadTriggered) {
          let errMsg = "";
          const currentFailedEls = Array.from(document.querySelectorAll(".appsDocsAiGenerativeaiVideoUiSidebarWizFailedvideogenerationthumbnailContainer"));
          const newFailedEl = currentFailedEls.find(el => !existingFailedEls.has(el));
          if (newFailedEl) {
            const errMsgEl = newFailedEl.querySelector(".appsDocsAiGenerativeaiVideoUiSidebarWizFailedvideogenerationthumbnailErrorMessage");
            errMsg = (errMsgEl ? errMsgEl.textContent : newFailedEl.textContent || "视频生成被拦截或失败").trim();
          }
          if (!errMsg) {
            const currentErrMsgs = Array.from(document.querySelectorAll(".appsDocsAiGenerativeaiVideoUiSidebarWizFailedvideogenerationthumbnailErrorMessage"));
            const newErrMsgEl = currentErrMsgs.find(el => !existingErrorMsgEls.has(el));
            if (newErrMsgEl) {
              errMsg = String(newErrMsgEl.textContent || "").trim();
            }
          }
          if (!errMsg) {
            const alertEls = Array.from(document.querySelectorAll('[role="alert"], [role="dialog"]'));
            for (const al of alertEls) {
              try { if (al.offsetParent === null) continue; } catch (_) {}
              const txt = String(al.textContent || "").trim();
              if (!txt || existingAlertTexts.has(txt)) continue;
              if (isVidsQuotaExhaustedMessage(txt)) {
                errMsg = txt.slice(0, 180);
                break;
              }
            }
          }
          if (errMsg) {
            if (isVidsQuotaExhaustedMessage(errMsg)) {
              vidsQuotaExhaustedReason = errMsg;
              state._vidsQuotaExhaustedReason = errMsg;
              console.warn(`[Vids] ⛔ 检测到 Vids 额度已达上限，立即停止本账号后续所有任务: ${errMsg}`);
              updateLineStatus(rIdx, lIdx, "failed", `[VIDS_QUOTA_EXHAUSTED] ${errMsg}`);
              for (let k = rIdx + 1; k < endRow; k++) {
                const kt = state.tasks[k];
                if (!kt) continue;
                if (kt.status?.[0] !== "success" && !(Array.isArray(kt.downloaded) && kt.downloaded[0])) {
                  updateLineStatus(k, 0, "failed", "[VIDS_QUOTA_EXHAUSTED] 账号额度已达上限，已跳过后续生成");
                }
              }
              showToast(`⛔ [Vids] 检测到视频生成次数已达上限（${errMsg.substring(0, 60)}），立即停止本账号剩余任务！`, 7000);
              break;
            }
            console.warn(`[Vids] ❌ 检测到 Vids 生成失败卡片: ${errMsg}`);
            updateLineStatus(rIdx, lIdx, "failed", `Vids 生成失败: ${errMsg}`);
            showToast(`⚠️ [Vids ${rIdx + 1}/${state.tasks.length}] 生成失败: ${errMsg.substring(0, 45)}`, 5000);
            break;
          }
        }

        // 3. 扫描侧边栏视频列表，寻找新生成的 <video>
        if (!downloadTriggered) {
          let foundVideoUrl = null;
          let foundGenId = null;

          const thumbContainers = Array.from(document.querySelectorAll(
            ".appsDocsAiGenerativeaiVideoUiSidebarWizSuccessfulvideogenerationthumbnailVideoGenerationThumbnailWithPromptContainer[data-generation-id], " +
            ".appsDocsAiGenerativeaiVideoUiSidebarWizVideogenerationthumbnailsContainer [data-generation-id]"
          ));

          for (const c of thumbContainers) {
            const gId = c.getAttribute("data-generation-id") || "";
            const v = c.querySelector("video");
            const rawSrc = v ? (v.getAttribute("src") || v.currentSrc || v.src || "") : "";
            const cleanSrc = rawSrc.trim().replace(/&amp;/g, "&");
            if (cleanSrc && cleanSrc.startsWith("https://")) {
              if ((gId && !existingGenIds.has(gId)) || !existingVideoUrls.has(cleanSrc)) {
                foundVideoUrl = cleanSrc;
                foundGenId = gId || `vids_${Date.now()}`;
                break;
              }
            }
          }

          // 兜底：直接扫描侧边栏内所有 video 标签
          if (!foundVideoUrl) {
            const allVideos = Array.from(document.querySelectorAll(
              ".appsDocsAiGenerativeaiVideoUiSidebarWizVideogenerationthumbnailsContainer video, " +
              "video.appsDocsAiGenerativeaiVideoUiSidebarWizSuccessfulvideogenerationthumbnailVideoGenerationThumbnail"
            ));
            for (const v of allVideos) {
              const rawSrc = v.getAttribute("src") || v.currentSrc || v.src || "";
              const cleanSrc = rawSrc.trim().replace(/&amp;/g, "&");
              if (cleanSrc && cleanSrc.startsWith("https://") && !existingVideoUrls.has(cleanSrc) && !downloadedUrlsSet.has(cleanSrc)) {
                const parentGenId = v.closest("[data-generation-id]")?.getAttribute("data-generation-id");
                foundVideoUrl = cleanSrc;
                foundGenId = parentGenId || `vids_${Date.now()}`;
                break;
              }
            }
          }

          if (foundVideoUrl && foundGenId) {
            console.log(`[Vids] 🎯 检测到新生成的视频! generationId=${foundGenId}, URL=${foundVideoUrl.substring(0, 100)}`);
            markDownloadedUrl(foundVideoUrl);
            existingVideoUrls.add(foundVideoUrl);
            existingGenIds.add(foundGenId);

            const binding = task.mediaBindings[lIdx];
            binding.mediaIds = [foundGenId];
            binding.readyIds = [foundGenId];
            binding.urls = { [foundGenId]: foundVideoUrl };
            task.videoUrls[lIdx] = foundVideoUrl;
            await saveState();

            // 统一走浏览器原生下载：直接保存到用户浏览器设置的默认下载路径下的 Flow/<任务名>/<文件名>.mp4，不再改写跨盘绝对路径
            const dlRes = await sendToExtension("download", {
              url: foundVideoUrl,
              filename: targetDownloadPath,
              task: {
                rowIndex: rIdx,
                lineIndex: lIdx,
                taskId: task.taskId,
                submissionId: binding.submissionId,
                mediaId: foundGenId,
                projectId: getStorageKey(),
                download_path: targetDownloadPath,
                flatFilename: targetDownloadPath.split("/").pop(),
                isVids: true
              }
            });

            if (dlRes?.success) {
              downloadTriggered = true;
              task.downloadIds[lIdx] = dlRes.downloadId;
              updateLineStatus(rIdx, lIdx, "generating", `视频已生成，正在下载保存至 ${targetDownloadPath}...`);
              showToast(`📥 [Vids ${rIdx + 1}/${state.tasks.length}] 视频生成完成，正在下载: ${targetDownloadPath}`, 3500);
              await saveState();
            } else {
              updateLineStatus(rIdx, lIdx, "failed", `视频下载失败: ${dlRes?.error || "未知错误"}`);
              break;
            }
          } else {
            updateLineStatus(rIdx, lIdx, "generating", `Google Vids 正在生成视频 (${waitedSec}s)...`);
          }
        }

        await delay(2000);
      }

      if (!isTaskCompleted && !isStopRequested && task.status[lIdx] !== "failed") {
        updateLineStatus(rIdx, lIdx, "failed", `Vids 生成或下载超时 (已等待 ${maxWaitSec} 秒)`);
      }

      state.currentLineIndex = 0;
      await saveState();

      if (vidsQuotaExhaustedReason) {
        onBatchFinished();
        return;
      }

      if (isStopRequested) {
        showToast("🎬 用户中断了 Vids 批量任务！");
        onBatchFinished();
        return;
      }

      if (isSingle) {
        showToast(`🎬 [Vids] 单项任务 #${rIdx + 1} 执行完成！`, 4000);
        onBatchFinished();
        return;
      }

      // 任务间隔等待 (严格遵循软件规则设置或面板设置，支持 0 秒及任意秒数)
      const rawInterval = (task.interval !== undefined && task.interval !== null) ? Number(task.interval) : Number(state.settings.interval);
      const intervalSec = (Number.isFinite(rawInterval) && rawInterval >= 0) ? rawInterval : 5;
      const intervalRand = (task.interval !== undefined && task.interval !== null) ? 0 : Math.max(0, Number(state.settings.intervalRandom) || 0);
      const waitTime = Math.round(intervalSec + Math.random() * intervalRand);
      if (waitTime > 0) {
        const targetEndTime = Date.now() + waitTime * 1000;
        while (Date.now() < targetEndTime) {
          if (isStopRequested) break;
          const rem = Math.max(1, Math.round((targetEndTime - Date.now()) / 1000));
          showToast(`✅ [Vids ${rIdx + 1}/${state.tasks.length}] 已完成！${rem} 秒后自动展开清空并开始下一项...`, 1500);
          await delay(1000);
        }
      }
    }

    showToast("🎉 [Vids] 所有队列任务的逐个生成与自动下载已全部完成！", 6000);
    onBatchFinished();
  }

  // ----------------------------------------------------
  // Flow 失败卡片 / 错误提示快照与增量检测（单窗并发检测到失败仅确认等 5 秒即跳过，绝不卡死）
  // ----------------------------------------------------
  const FLOW_TILE_FAIL_HEADING_RE = /(?:^|\n)\s*(?:失败|失敗|Failed|Generation failed|Error)\s*(?:$|\n)/i;
  const FLOW_TILE_FAIL_BODY_RE = /我们发现了一些异常活动|異常活動|不尋常的活動|unusual activity|退还本次生成的费用|退還本次生成的費用|refund(?:ed|ing)?[\s\w]*credit|无法生成|無法生成|生成失败|生成失敗|致命错误|致命錯誤|fatal error|发生错误|發生錯誤|出错了|出錯了|出现问题|出現問題|暂时无法|暫時無法|无法处理|無法處理|请求过多|請求過多|尝试次数过多|something went wrong|couldn['’]t generate|could not generate|unable to generate|cannot generate|failed to generate|generation failed|too many requests|try again later|not enough credits|insufficient credits|积分不足|點數不足|点数不足|violates?\s+(?:our|the)?\s*(?:policy|policies|guidelines|terms)|违反(?:了)?[^。\n]{0,16}政策|違反(?:了)?[^。\n]{0,16}政策/i;
  const FLOW_TOAST_FAIL_RE = /我们发现了一些异常活动|異常活動|不尋常的活動|unusual activity|致命错误|致命錯誤|fatal error|无法生成|無法生成|生成失败|生成失敗|发生错误|發生錯誤|出错了|出錯了|出现问题|出現問題|暂时无法|暫時無法|请求过多|請求過多|尝试次数过多|something went wrong|couldn['’]t generate|could not generate|unable to generate|cannot generate|failed to generate|generation failed|too many requests|try again later|not enough credits|insufficient credits|积分不足|點數不足|点数不足|violates?\s+(?:our|the)?\s*(?:policy|policies|guidelines|terms)/i;

  function collectFlowFailureSnapshot() {
    const signatures = new Set();
    const reasons = [];
    let count = 0;
    let toastReason = "";
    try {
      const main = document.querySelector("main") || document.body;
      const excludeSel = "#flow-batch-overlay, #flow-import-dialog, #flow-batch-toast, header, nav, flow-header, .base-prompt-box, flow-prompt-box, .cdk-overlay-container";
      const tileSel = "flow-error-tile, flow-grid-tile-container, flow-video-tile, flow-media-tile, [class*='error-tile'], [class*='failed-tile']";
      if (main) {
        const candidates = Array.from(main.querySelectorAll(tileSel));
        const seenNodes = new Set();
        for (const el of candidates) {
          if (!el || seenNodes.has(el)) continue;
          if (typeof el.closest === "function" && el.closest(excludeSel)) continue;
          // 跳过已有外层同类容器的子节点，避免重复计数
          if (el.parentElement && typeof el.parentElement.closest === "function" && el.parentElement.closest(tileSel)) {
            if (String(el.tagName || "").toUpperCase() !== "FLOW-ERROR-TILE") continue;
          }
          // 已经包含有效视频或生成的视频缩略图的卡片不是失败卡
          if (el.querySelector && (el.querySelector("video") || el.querySelector("img.thumbnail[src*='flow-content.google/image/']"))) {
            continue;
          }
          const rawText = String(el.innerText || el.textContent || "").trim();
          const isExplicitErrTag = String(el.tagName || "").toUpperCase() === "FLOW-ERROR-TILE";
          if (!isExplicitErrTag && (!rawText || rawText.length > 600)) continue;
          if (isExplicitErrTag || FLOW_TILE_FAIL_HEADING_RE.test(rawText) || FLOW_TILE_FAIL_BODY_RE.test(rawText)) {
            seenNodes.add(el);
            count++;
            const normText = rawText.replace(/\s+/g, " ").trim().slice(0, 140);
            const sig = `${count}:${normText}`;
            signatures.add(sig);
            const matchedBody = rawText.match(FLOW_TILE_FAIL_BODY_RE);
            reasons.push(matchedBody ? matchedBody[0].trim() : (normText.slice(0, 48) || "Flow 提示失败"));
          }
        }
      }
      // 检测页面底部/浮层的报错提示条（snackbar / alert），排除本插件自身元素
      const alerts = Array.from(document.querySelectorAll("[role='alert'], simple-snack-bar, .mat-mdc-snack-bar-label, mat-snack-bar-container"));
      for (const al of alerts) {
        if (!al || (typeof al.closest === "function" && al.closest("#flow-batch-overlay, #flow-import-dialog, #flow-batch-toast"))) continue;
        const t = String(al.innerText || al.textContent || "").replace(/\s+/g, " ").trim();
        if (t && t.length <= 400 && FLOW_TOAST_FAIL_RE.test(t)) {
          toastReason = t.slice(0, 80);
          break;
        }
      }
    } catch (_) {}
    return { count, signatures, reasons, toastReason };
  }

  function detectNewFlowFailure(preSnap) {
    const base = preSnap || { count: 0, signatures: new Set(), reasons: [], toastReason: "" };
    const cur = collectFlowFailureSnapshot();
    if (cur.count > base.count) {
      return {
        detected: true,
        source: "dom_tile",
        reason: cur.reasons[0] || "Flow 页面卡片提示失败",
        count: cur.count
      };
    }
    for (const sig of cur.signatures) {
      if (!base.signatures.has(sig)) {
        return {
          detected: true,
          source: "dom_tile",
          reason: cur.reasons[0] || "Flow 页面卡片提示失败",
          count: cur.count
        };
      }
    }
    if (cur.toastReason && cur.toastReason !== base.toastReason) {
      return {
        detected: true,
        source: "dom_toast",
        reason: cur.toastReason,
        count: cur.count
      };
    }
    return null;
  }

  async function runBatch(singleRowIndex = null) {
    if (isVidsPage()) {
      return await runVidsBatch(singleRowIndex);
    }
    state.isSuspended = false;

    // 激活后台防休眠引擎，保证失焦/后台平稳高频运行
    enableTabKeepAlive();

    // 若页面默认开启了「Flow 智能体」，必须先关闭以恢复常规视频/首尾帧/素材生成界面
    try { await ensureFlowAgentModeOff({ maxWaitMs: 4500, probeWaitMs: 1200 }); } catch (_) {}

    // 校验页面生成组件是否就绪 (ProseMirror 富文本框与生成按钮，若默认时长积分不足导致 ! 警告遮挡生成按钮但设置按钮已就绪也放行)
    let editor = document.querySelector("flow-rich-text-editor div.ProseMirror") || document.querySelector("div.ProseMirror[contenteditable='true']");
    let genBtn = findFlowGenerateButton();
    let settingsBtnReady = findFlowSettingsTriggerButton();

    if (!editor || (!genBtn && !settingsBtnReady)) {
      console.log("[FlowUI] 正在等待页面 ProseMirror 提示词框及生成/设置按钮就绪...");
      for (let w = 0; w < 6; w++) {
        await delay(500);
        editor = document.querySelector("flow-rich-text-editor div.ProseMirror") || document.querySelector("div.ProseMirror[contenteditable='true']");
        genBtn = findFlowGenerateButton();
        settingsBtnReady = findFlowSettingsTriggerButton();
        if (editor && (genBtn || settingsBtnReady)) break;
      }
    }

    if (editor && !genBtn && settingsBtnReady) {
      console.log("[FlowUI] 提示词框与设置按钮已就绪（提交按钮暂不可见，可能因当前默认时长积分不足，将在同步目标时长后激活）");
    }

    if (!editor || (!genBtn && !settingsBtnReady)) {
      if (!location.href.includes("/project/")) {
        onBatchFinished();
        alert("请先进入具体的 Flow 项目页面 (例如 https://flow.google.com/project/...) 再启动批量生成！");
        return;
      }
      console.warn("[FlowUI] 提示词框或生成按钮未完全定位，将在执行时进行动态查找...");
    }

    const validTasks = state.tasks.filter(t => getTaskPromptEntries(t).length > 0);
    if (!validTasks.length) {
      disableTabKeepAlive();
      alert("无可执行生成任务！(任务列表为空或提示词未填)");
      return;
    }

    if (isStopRequested) {
      disableTabKeepAlive();
      return;
    }

    // 生成前自动把缺失的本地图片上传到 Flow（以图片名字为主，已存在或已确认上传的自动跳过）
    try {
      const isSingleRun = singleRowIndex !== null && typeof singleRowIndex === "number";
      const uploadOpts = {
        respectRegistry: true,
        requireRegistryForLocalPath: false
      };
      const needUpload = getTasksNeedingUpload(isSingleRun ? singleRowIndex : null, uploadOpts);
      if (needUpload.length) {
        console.log(`[Batch] 检测到 ${needUpload.length} 张图片尚未在当前项目确认上传，先执行本地图片上传:`, needUpload.map(u => `${u.name}(${u.role})`));
        const up = await uploadLocalImagesToFlow({
          rowFilter: isSingleRun ? singleRowIndex : null,
          silent: true,
          respectRegistry: true,
          requireRegistryForLocalPath: false
        });
        if (!up.ok && up.uploaded === 0 && up.missing.length) {
          const reasonMsg = up.error ? `（原因：${up.error}）` : "";
          showToast(`❌ 本地图片未能上传到 Flow：${up.missing.slice(0, 3).join("、")} ${reasonMsg}，已暂停启动生成，避免无图空跑！`, 10000);
          return;
        }
      }
    } catch (upErr) {
      console.warn("[Batch] 自动上传本地图片异常:", upErr);
      showToast(`❌ 自动上传本地图片异常：${upErr.message}，已暂停启动生成`, 8000);
      return;
    }
    if (isStopRequested) return;
    state.isRunning = true;
    
    document.getElementById("btn-start-batch").style.setProperty("display", "none", "important");
    document.getElementById("btn-stop-batch").style.setProperty("display", "inline-flex", "important");
    
    const isSingle = singleRowIndex !== null && typeof singleRowIndex === "number";
    showToast(isSingle ? `开始执行单项任务 #${singleRowIndex + 1}...` : "开始自动化批量生成队列...");
    
    const intervalSec = state.settings.interval;
    const intervalRand = state.settings.intervalRandom;

    // 防御性游标校准：若断点索引越界、全部任务均为全新导入的 pending 状态、或当前索引之后已无待跑项但前面有未完成项，强制从第 0 行起步
    if (!isSingle) {
      const hasPendingAtOrAfter = (fromIdx) => {
        for (let i = Math.max(0, fromIdx); i < state.tasks.length; i++) {
          const t = state.tasks[i];
          const entries = getTaskPromptEntries(t);
          if (!entries.length) continue;
          for (let j = 0; j < entries.length; j++) {
            if (t.status?.[j] !== "success" && !(Array.isArray(t.downloaded) && t.downloaded[j])) {
              return true;
            }
          }
        }
        return false;
      };
      const allFreshPending = state.tasks.length > 0 && state.tasks.every(t =>
        (t.status || []).every(s => s === "pending") && !(t.downloaded || []).some(Boolean)
      );
      const curIdx = Number(state.currentIndex) || 0;
      if (curIdx >= state.tasks.length || allFreshPending || (!hasPendingAtOrAfter(curIdx) && hasPendingAtOrAfter(0))) {
        state.currentIndex = 0;
        state.currentLineIndex = 0;
      }
    }

    const startRow = isSingle ? singleRowIndex : (state.currentIndex || 0);
    const endRow = isSingle ? (singleRowIndex + 1) : state.tasks.length;
    const useFixedWaitMode = !isSingle && !!state.settings.useFixedWait;
    const fixedWaitSec = Math.max(1, Math.min(600, Number(state.settings.fixedWaitInterval) || 20));
    const inFlightEntries = [];

    // 单条在途任务状态检测与自动下载（串行模式与固定等待并发模式共用）
    async function pollSingleInFlightEntry(entry) {
      if (!entry || entry.done) return true;
      const rIdx = entry.rIdx;
      const lIdx = entry.lIdx;
      const task = state.tasks[rIdx];
      if (!task) {
        entry.done = true;
        return true;
      }
      const elapsedNow = (Date.now() - entry.submittedAt) / 1000;
      const binding = task.mediaBindings?.[lIdx];
      const effectiveLimit = ((entry.downloadTriggered && task.downloadIds?.[lIdx]) || binding?.downloading)
        ? (entry.maxWaitSec + 45)
        : entry.maxWaitSec;

      if (task.downloadIds?.[lIdx] && !task.downloaded[lIdx]) {
        const downloadState = await sendToExtension("getDownloadStatus", { downloadId: task.downloadIds[lIdx] });
        if (downloadState?.state === "complete") {
          task.downloadIds[lIdx] = null;
          task.downloaded[lIdx] = true;
          updateLineStatus(rIdx, lIdx, "success", "视频下载已完成");
        } else if (downloadState?.state === "interrupted") {
          task.downloadIds[lIdx] = null;
          entry.downloadTriggered = false;
          if (binding) {
            binding.downloadFailCount = (binding.downloadFailCount || 0) + 1;
            if (binding.downloadFailCount < 3) {
              binding.urls = {};
              updateLineStatus(rIdx, lIdx, "generating", `下载中断 (${downloadState.error || "未知原因"})，正在刷新视频直链重试 (${binding.downloadFailCount}/3)...`);
            } else {
              updateLineStatus(rIdx, lIdx, "failed", `视频已生成，下载中断: ${downloadState.error || "未知原因"}。可重试下载。`);
            }
          } else {
            updateLineStatus(rIdx, lIdx, "failed", `视频已生成，下载中断: ${downloadState.error || "未知原因"}。可重试下载。`);
          }
        }
      }
      if (!task.downloadIds?.[lIdx] && entry.downloadTriggered && !task.downloaded[lIdx]) {
        entry.downloadTriggered = false;
      }
      if (task.status[lIdx] === "failed") {
        entry.done = true;
        return true;
      }
      if (task.status[lIdx] === "success" || (Array.isArray(task.downloaded) && task.downloaded[lIdx])) {
        if (task.status[lIdx] !== "success") {
          updateLineStatus(rIdx, lIdx, "success", "视频下载已完成");
        }
        entry.done = true;
        return true;
      }
      if (elapsedNow >= effectiveLimit) {
        updateLineStatus(rIdx, lIdx, "failed", `生成或下载超时 (等待超过 ${entry.maxWaitSec} 秒)`);
        entry.failedFastOrTimedOut = true;
        entry.done = true;
        return true;
      }

      let isVideoGenerated = false;
      const boundMediaIds = binding?.mediaIds || [];
      let targetVideoUrl = null;
      for (const mId of boundMediaIds) {
        const candidateUrl = (binding.urls?.[mId] && isValidFlowVideoUrl(binding.urls[mId]))
          ? binding.urls[mId]
          : discoveredVideoUrlsById.get(mId);
        if (candidateUrl && isValidFlowVideoUrl(candidateUrl)) {
          targetVideoUrl = candidateUrl;
          isVideoGenerated = true;
          if (!binding.readyIds.includes(mId)) binding.readyIds.push(mId);
          binding.urls = binding.urls || {};
          binding.urls[mId] = candidateUrl;
          break;
        }
      }

      if (!isVideoGenerated && binding && (boundMediaIds.length > 0 || !useFixedWaitMode)) {
        const thumbImgs = Array.from(document.querySelectorAll("img[src*='flow-content.google/image/']")).filter(isVideoThumbnailImg);
        for (const img of thumbImgs) {
          const imgSrc = (img.getAttribute("src") || img.src || "").trim().replace(/&amp;/g, "&");
          const thumbId = mediaIdFromImageThumbnailUrl(imgSrc);
          if (!thumbId) continue;
          const isTargetThumb = (boundMediaIds.length > 0 && boundMediaIds.includes(thumbId)) ||
                                (!useFixedWaitMode && boundMediaIds.length === 0 && !wasVideoSeen(`https://flow-content.google/video/${thumbId}`));
          if (isTargetThumb) {
            if (boundMediaIds.length === 0) {
              binding.mediaIds = [thumbId];
              boundMediaIds.push(thumbId);
              await saveState();
            }
            const cachedVideoUrl = discoveredVideoUrlsById.get(thumbId);
            if (cachedVideoUrl && isValidFlowVideoUrl(cachedVideoUrl)) {
              if (!binding.readyIds.includes(thumbId)) binding.readyIds.push(thumbId);
              binding.urls = binding.urls || {};
              binding.urls[thumbId] = cachedVideoUrl;
              targetVideoUrl = cachedVideoUrl;
              isVideoGenerated = true;
              break;
            }
            if (!entry.thumbFirstSeenAt) entry.thumbFirstSeenAt = Date.now();
            triggerTileHover(img);
            if (!useFixedWaitMode && (Date.now() - entry.thumbFirstSeenAt) >= 8000 && entry.nativeHoverCount < 4) {
              try {
                const rect = img.getBoundingClientRect();
                if (rect.width > 0 && rect.height > 0) {
                  entry.nativeHoverCount++;
                  await sendToExtension("nativeHover", { x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2) });
                  await delay(350);
                }
              } catch (_) {}
            }
          }
        }
      }

      if (!isVideoGenerated && binding && (boundMediaIds.length > 0 || !useFixedWaitMode)) {
        const targetBatchContainer = findCurrentBatchContainer(task, lIdx);
        const candidateVideos = [
          ...(targetBatchContainer ? Array.from(targetBatchContainer.querySelectorAll("video")) : []),
          ...Array.from(document.querySelectorAll("flow-video-tile video, flow-grid-tile-container video, video"))
        ];
        for (const v of new Set(candidateVideos)) {
          const rawSrc = (typeof v.getAttribute === "function" ? v.getAttribute("src") : null) || v.currentSrc || v.src;
          const src = (rawSrc || "").trim().replace(/&amp;/g, "&");
          if (src && !isStaticShowcaseAsset(src) && isValidFlowVideoUrl(src)) {
            const vidId = mediaIdFromVideoUrl(src);
            if (vidId) discoveredVideoUrlsById.set(vidId, src);
            if (vidId && boundMediaIds.length > 0 && boundMediaIds.includes(vidId)) {
              isVideoGenerated = true;
              targetVideoUrl = src;
              if (!binding.readyIds.includes(vidId)) binding.readyIds.push(vidId);
              binding.urls = binding.urls || {};
              binding.urls[vidId] = src;
              break;
            }
          }
        }
      }

      if (isVideoGenerated && targetVideoUrl) {
        entry.failDetectedAt = 0;
        entry.failDetectedReason = "";
        if (task.downloadIds?.[lIdx]) {
          entry.downloadTriggered = true;
        } else if (!entry.downloadTriggered && !(Array.isArray(task.downloaded) && task.downloaded[lIdx])) {
          const dlOk = await triggerAutoDownload(targetVideoUrl, mediaIdFromVideoUrl(targetVideoUrl));
          if (dlOk || task.downloadIds?.[lIdx]) {
            entry.downloadTriggered = true;
            if (task.status?.[lIdx] === "success" && Array.isArray(task.downloaded) && task.downloaded[lIdx]) {
              entry.done = true;
              return true;
            }
            updateLineStatus(rIdx, lIdx, "generating", `视频已就绪，已发起下载 (${Math.round(elapsedNow)}s)...`);
          }
        }
      } else if (!entry.downloadTriggered && !task.downloaded[lIdx] && !entry.thumbFirstSeenAt) {
        const rpcFail = (rIdx === state.currentIndex) ? (window.currentProcess?.rpcFailure || null) : null;
        const domFail = !useFixedWaitMode ? detectNewFlowFailure(entry.preSubmitFailSnap) : null;
        if (rpcFail || domFail) {
          if (!entry.failDetectedAt) {
            entry.failDetectedAt = Date.now();
            entry.failDetectedReason = String((rpcFail?.reason || domFail?.reason || "Flow 提示生成失败"))
              .replace(/\s+/g, " ")
              .trim()
              .slice(0, 72);
          }
        }
        if (entry.failDetectedAt > 0 && ((Date.now() - entry.failDetectedAt) / 1000) >= entry.failFastSec) {
          updateLineStatus(rIdx, lIdx, "failed", `Flow 提示失败（${entry.failDetectedReason}），已等待 ${entry.failFastSec}s 自动跳过`);
          entry.failedFastOrTimedOut = true;
          entry.done = true;
          return true;
        }
        if (!task.downloaded[lIdx]) {
          const waitHint = entry.failDetectedAt > 0
            ? `⚠️ 提示失败（${entry.failDetectedReason}），确认 ${Math.max(1, Math.ceil(entry.failFastSec - (Date.now() - entry.failDetectedAt) / 1000))}s...`
            : (boundMediaIds.length > 0
              ? `渲染生成中 (${Math.round(elapsedNow)}s/${entry.maxWaitSec}s)...`
              : `正在等待分配 ID (${Math.round(elapsedNow)}s/${entry.maxWaitSec}s)...`);
          updateLineStatus(rIdx, lIdx, "generating", waitHint);
        }
      }
      return false;
    }

    if (useFixedWaitMode) {
      showToast(`⏩ 已开启固定等待模式：每 ${fixedWaitSec} 秒自动提交下一任务，结束后统一等待下载完成`, 4500);
    }

    // 读取存储中的断点索引继续运行，实现断点续跑
    for (let rIdx = startRow; rIdx < endRow; rIdx++) {
      state.currentIndex = rIdx;
      await saveState();

      let task = state.tasks[rIdx];
      const lines = getTaskPromptEntries(task);
      if (!lines.length) continue;
      if (!task.image) task.image = { displayName: `任务_${rIdx + 1}`, primaryMediaKey: "" };

      // 严禁按换行符拆分多任务：无论任何模式，一条任务始终只执行 1 次完整提示词
      {
        task = state.tasks[rIdx] || task;
        state.currentLineIndex = 0;
        const lIdx = 0;
        await saveState();

        if (isStopRequested) {
          showToast("用户中断了批量任务！");
          onBatchFinished();
          return;
        }

        // 跳过已经成功的行
        if (task.status[lIdx] === "success" || (Array.isArray(task.downloaded) && task.downloaded[lIdx])) continue;

        if (!useFixedWaitMode) {
          state.activeTasksQueue = [];
          state.taskRecord = {};
          window.currentProcess = null;
        }
        snapshotCurrentDomMedia();
        const lineText = lines[lIdx];
        // 允许单个任务有设定好的 duration，否则动态计算
        const duration = normalizeDuration(task.duration, calculateDuration(lineText));
        const preset = state.presets.find(p => p.name === task.preset);
        const parsedPreset = parsePreset(preset?.content);

        updateLineStatus(rIdx, lIdx, "pending", "排队准备提交...");
        
        let submitOk = false;
        if (task.mediaBindings?.[lIdx]?.schema === 2 && Array.isArray(task.mediaBindings?.[lIdx]?.mediaIds) && task.mediaBindings[lIdx].mediaIds.length > 0) {
          submitOk = await retrySavedVideo(task, rIdx, lIdx);
        } else if (task.mediaBindings?.[lIdx]) {
          task.mediaBindings[lIdx] = null;
        }
        const preSubmitFailSnap = collectFlowFailureSnapshot();
        const maxSubTries = (Number.isFinite(Number(task.maxSubmitAttempts)) && Number(task.maxSubmitAttempts) >= 1)
          ? Math.floor(Number(task.maxSubmitAttempts))
          : 2;
        for (let subTry = 0; !(task.mediaBindings?.[lIdx]?.schema === 2 && task.mediaBindings?.[lIdx]?.mediaIds?.length > 0) && subTry < maxSubTries; subTry++) {
          try {
            if (isStopRequested) return;
            console.log(`[Batch] 自动提交: Row=${rIdx}, Line=${lIdx}, Text=${lineText}, Duration=${duration}`);
            
            await submitTaskToPage({
              image: task.image,
              referenceImages: Array.isArray(task.referenceImages) ? task.referenceImages : null,
              endImage: task.endImage || null,
              voiceName: task.voiceName || "",
              voiceStyle: task.voiceStyle || "",
              lineText: lineText,
              presetBefore: parsedPreset.before,
              presetAfter: parsedPreset.after,
              footageType: task.endImage ? "VIDEO_FRAMES" : task.footageType,
              count: task.count,
              duration: duration,
              rowIndex: rIdx,
              lineIndex: lIdx,
              download_path: task.download_path,
              resolution: task.resolution,
              aspectRatio: task.aspectRatio,
              videoModel: task.videoModel
            });

            if (!task.downloaded[lIdx] && !isStopRequested) updateLineStatus(rIdx, lIdx, "generating", "已提交到 Flow，等待对应媒体 ID 生成完成...");
            state.retryCount = 0;
            await saveState();
            submitOk = true;
            break;
            
          } catch (err) {
            console.error(`[Batch] 第 ${subTry + 1} 次提交触发异常:`, err);
            if (err.configurationError) {
              updateLineStatus(rIdx, lIdx, "failed", `未提交生成：${err.message}`);
              break;
            }
            if (subTry + 1 < maxSubTries) {
              updateLineStatus(rIdx, lIdx, "pending", `提交受阻: ${err.message}，正在等待 3 秒后重试...`);
              await delay(3000);
            } else {
              updateLineStatus(rIdx, lIdx, "failed", "提交失败: " + err.message);
              await saveState();
            }
          }
        }

        if (!submitOk) {
          console.warn(`[Batch] 任务 (Row=${rIdx}, Line=${lIdx}) 提交失败，自动流转至下一项`);
          continue;
        }

        // ── 固定等待时间并发模式：提交后等待 fixedWaitSec 秒直接进下一条，倒计时期间持续轮询下载全部在途任务 ──
        if (useFixedWaitMode) {
          const maxWaitSecFw = (task.maxWaitSec != null && Number.isFinite(Number(task.maxWaitSec)))
            ? Math.max(30, Math.min(600, Number(task.maxWaitSec)))
            : Math.max(60, Number(state.settings.maxWaitTime) || 300);
          const failFastSecFw = Math.max(3, Math.min(120, Number(task.failFastSec ?? state.settings.failFastWaitSec ?? 5) || 5));
          const fwEntry = {
            rIdx,
            lIdx,
            submittedAt: Date.now(),
            maxWaitSec: maxWaitSecFw,
            failFastSec: failFastSecFw,
            preSubmitFailSnap,
            failDetectedAt: 0,
            failDetectedReason: "",
            downloadTriggered: false,
            thumbFirstSeenAt: 0,
            nativeHoverCount: 0,
            failedFastOrTimedOut: false,
            done: false
          };
          inFlightEntries.push(fwEntry);

          // 短暂等待最多 2.5s 让当前提交 RPC 返回并绑定 mediaIds（计入固定等待总时间）
          const bindWaitEnd = Date.now() + Math.min(2500, fixedWaitSec * 1000);
          while (Date.now() < bindWaitEnd && !isStopRequested) {
            const bNow = (state.tasks[rIdx] || task)?.mediaBindings?.[lIdx];
            if (bNow?.mediaIds?.length > 0) break;
            await delay(300);
          }

          const hasMoreRowsFw = (rIdx + 1 < endRow);
          if (hasMoreRowsFw && !isStopRequested) {
            await clearFlowPromptBox(`固定等待模式：任务 #${rIdx + 1} 已提交，清空准备下一条`);
            const nextSubmitAt = fwEntry.submittedAt + fixedWaitSec * 1000;
            while (Date.now() < nextSubmitAt && !isStopRequested) {
              for (const ent of inFlightEntries) {
                if (!ent.done) {
                  try { await pollSingleInFlightEntry(ent); } catch (_) {}
                }
              }
              const activeInFlight = inFlightEntries.filter(e => !e.done).length;
              const remSec = Math.max(1, Math.ceil((nextSubmitAt - Date.now()) / 1000));
              if (Date.now() < nextSubmitAt) {
                showToast(`⏩ 固定等待：剩余 ${remSec} 秒提交下一条（进行中 ${activeInFlight} 个）...`, 1600);
                await delay(Math.min(1500, Math.max(200, nextSubmitAt - Date.now())));
              }
            }
            if (!isStopRequested) {
              await clearFlowPromptBox("进入下一任务前二次确认清空");
            }
          }
          continue;
        }

        // ====================================================
        // 核心等待逻辑：高精度状态检测 + 失败 5s 快速止损 + 正常生成限时（单窗并发 90s）+ 严格下载完成后流转
        // ====================================================
        const maxWaitSec = (task.maxWaitSec != null && Number.isFinite(Number(task.maxWaitSec)))
          ? Math.max(30, Math.min(600, Number(task.maxWaitSec)))
          : Math.max(60, Number(state.settings.maxWaitTime) || 300);
        const failFastSec = Math.max(3, Math.min(120, Number(task.failFastSec ?? state.settings.failFastWaitSec ?? 5) || 5));
        let waitedSec = 0;
        let isTaskCompleted = false;
        let downloadTriggered = false;
        let nativeHoverCount = 0;
        let thumbFirstSeenAt = 0;
        let failDetectedAt = 0;
        let failDetectedReason = "";
        let failedFastOrTimedOut = false;
        const waitStartTime = Date.now();
        while (true) {
          const elapsedNow = (Date.now() - waitStartTime) / 1000;
          // 始终获取最新内存引用，严防中途面板重载或存储同步导致引用分离
          task = state.tasks[rIdx] || task;
          const binding = task.mediaBindings?.[lIdx];
          // 正常生成严格受 maxWaitSec（单窗并发 90s）约束；仅当视频已出片且正在解析原片/等待高清或下载文件时给予最多 45s 收尾宽限
          const effectiveLimit = ((downloadTriggered && task.downloadIds?.[lIdx]) || binding?.downloading) ? (maxWaitSec + 45) : maxWaitSec;
          if (elapsedNow >= effectiveLimit) break;
          if (isStopRequested) break;
          console.log(`[Batch] ⏳ 等待中 (${Math.round(waitedSec)}s/${maxWaitSec}s): Row=${rIdx}, Line=${lIdx}, status=${task.status[lIdx]}, downloaded=${task.downloaded[lIdx]}, downloadId=${task.downloadIds?.[lIdx] || '无'}, mediaIds=${JSON.stringify(binding?.mediaIds || [])}, readyIds=${JSON.stringify(binding?.readyIds || [])}`);

          if (task.downloadIds?.[lIdx] && !task.downloaded[lIdx]) {
            console.log(`[Batch] 🔍 正在查询后台下载状态: downloadId=${task.downloadIds[lIdx]}...`);
            const downloadState = await sendToExtension("getDownloadStatus", { downloadId: task.downloadIds[lIdx] });
            console.log(`[Batch] 📥 后台下载状态返回: downloadId=${task.downloadIds[lIdx]}, state=${downloadState?.state}, error=${downloadState?.error || '无'}`);
            if (downloadState?.state === "complete") {
              task.downloadIds[lIdx] = null;
              task.downloaded[lIdx] = true;
              updateLineStatus(rIdx, lIdx, "success", "视频下载已完成");
            } else if (downloadState?.state === "interrupted") {
              task.downloadIds[lIdx] = null;
              downloadTriggered = false;
              if (binding) {
                binding.downloadFailCount = (binding.downloadFailCount || 0) + 1;
                if (binding.downloadFailCount < 3) {
                  console.warn(`[Batch] ⚠️ 下载中断 (${downloadState.error})，正在刷新签名直链自动重试 (${binding.downloadFailCount}/3)...`);
                  binding.urls = {};
                  updateLineStatus(rIdx, lIdx, "generating", `下载中断 (${downloadState.error || "未知原因"})，正在刷新视频直链重试 (${binding.downloadFailCount}/3)...`);
                } else {
                  updateLineStatus(rIdx, lIdx, "failed", `视频已生成，下载中断: ${downloadState.error || "未知原因"}。可重试下载。`);
                }
              } else {
                updateLineStatus(rIdx, lIdx, "failed", `视频已生成，下载中断: ${downloadState.error || "未知原因"}。可重试下载。`);
              }
            }
          }
          if (!task.downloadIds?.[lIdx] && downloadTriggered && !task.downloaded[lIdx]) {
            downloadTriggered = false;
          }
          if (task.status[lIdx] === "failed") {
            console.warn(`[Batch] ⚠️ 当前行状态已为 failed，退出等待循环: Row=${rIdx}, Line=${lIdx}, message=${task.message[lIdx]}`);
            break;
          }
          // 1. 检查该任务行是否已经完成下载 (status 变为 success 或 downloaded[lIdx] 变为 true)
          if (task.status[lIdx] === "success" || (Array.isArray(task.downloaded) && task.downloaded[lIdx])) {
            if (task.status[lIdx] !== "success") {
              updateLineStatus(rIdx, lIdx, "success", "视频下载已完成");
            }
            isTaskCompleted = true;
            console.log(`[Batch] 任务已确认生成并下载成功！(Row=${rIdx}, Line=${lIdx}, 耗时=${Math.round(waitedSec)}s)`);
            break;
          }

          let isVideoGenerated = false;

          const boundMediaIds = binding?.mediaIds || [];

          // 2. 检查是否有已就绪的本任务媒体直链 (来自 flow-proxy RPC 拦截缓存或 DOMWatcher)
          let targetVideoUrl = null;
          for (const mId of boundMediaIds) {
            const candidateUrl = (binding.urls?.[mId] && isValidFlowVideoUrl(binding.urls[mId]))
              ? binding.urls[mId]
              : discoveredVideoUrlsById.get(mId);
            if (candidateUrl && isValidFlowVideoUrl(candidateUrl)) {
              targetVideoUrl = candidateUrl;
              isVideoGenerated = true;
              if (!binding.readyIds.includes(mId)) binding.readyIds.push(mId);
              binding.urls = binding.urls || {};
              binding.urls[mId] = candidateUrl;
              console.log(`[Batch] 🎯 找到当前任务已绑定的有效签名直链 (mediaId=${mId}): ${targetVideoUrl.substring(0, 80)}`);
              break;
            }
          }

          // 3. 扫描并悬停页面视频图块与新生成的视频缩略图 (<img class="thumbnail" alt="生成的视频缩略图">)
          const targetBatchContainer = findCurrentBatchContainer(task, lIdx);
          const allVideoTiles = [
            ...(targetBatchContainer ? queryVideoTileElements(targetBatchContainer) : []),
            ...queryVideoTileElements(document)
          ];
          const uniqueTiles = [...new Set(allVideoTiles)];
          for (const tile of uniqueTiles) {
            triggerTileHover(tile);
          }

          // 3.5 检测提交后新渲染的视频缩略图 <img class="thumbnail" alt="生成的视频缩略图" src="https://flow-content.google/image/<uuid>?...">
          if (!isVideoGenerated && binding) {
            const thumbImgs = Array.from(document.querySelectorAll("img[src*='flow-content.google/image/']")).filter(isVideoThumbnailImg);
            for (const img of thumbImgs) {
              const imgSrc = (img.getAttribute("src") || img.src || "").trim().replace(/&amp;/g, "&");
              const thumbId = mediaIdFromImageThumbnailUrl(imgSrc);
              if (!thumbId) continue;
              const isTargetThumb = (boundMediaIds.length > 0 && boundMediaIds.includes(thumbId)) ||
                                    (boundMediaIds.length === 0 && !wasVideoSeen(`https://flow-content.google/video/${thumbId}`));
              if (isTargetThumb) {
                if (boundMediaIds.length === 0) {
                  console.log(`[Batch] 🎯 从新生成的视频缩略图 <img class="thumbnail"> 识别并绑定任务媒体 ID: ${thumbId}`);
                  binding.mediaIds = [thumbId];
                  boundMediaIds.push(thumbId);
                  await saveState();
                }
                const cachedVideoUrl = discoveredVideoUrlsById.get(thumbId);
                if (cachedVideoUrl && isValidFlowVideoUrl(cachedVideoUrl)) {
                  console.log(`[Batch] 🎉 从网络缓存直接命中缩略图 (${thumbId}) 对应的完整签名视频直链!`);
                  if (!binding.readyIds.includes(thumbId)) binding.readyIds.push(thumbId);
                  binding.urls = binding.urls || {};
                  binding.urls[thumbId] = cachedVideoUrl;
                  targetVideoUrl = cachedVideoUrl;
                  isVideoGenerated = true;
                  break;
                }
                // 优先用零 debugger 的 DOM 悬停 + flow-proxy 网络直链拦截唤醒 <video>，8s 后仍未拿到直链才使用 CDP nativeHover 兜底
                if (!thumbFirstSeenAt) thumbFirstSeenAt = Date.now();
                triggerTileHover(img);
                if ((Date.now() - thumbFirstSeenAt) >= 8000 && nativeHoverCount < 4) {
                  try {
                    const rect = img.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0) {
                      nativeHoverCount++;
                      const hx = Math.round(rect.left + rect.width / 2);
                      const hy = Math.round(rect.top + rect.height / 2);
                      console.log(`[Batch] 🖱️ 对新视频缩略图 (${thumbId}) 发送硬件级鼠标悬停兜底 @(${hx}, ${hy}) 以唤醒 <video> 标签...`);
                      await sendToExtension("nativeHover", { x: hx, y: hy });
                      await delay(350);
                    }
                  } catch (_) {}
                }
              }
            }
          }

          // 4. 校验全页面 DOM 视频：优先检查 targetBatchContainer，同时兜底扫描全页面所有 <video>，绝不因容器误判漏掉新视频
          if (!isVideoGenerated) {
            const candidateVideos = [
              ...(targetBatchContainer ? Array.from(targetBatchContainer.querySelectorAll("video")) : []),
              ...Array.from(document.querySelectorAll("flow-video-tile video, flow-grid-tile-container video, video"))
            ];
            const uniqueVideos = [...new Set(candidateVideos)];

            for (const v of uniqueVideos) {
              const rawSrc = (typeof v.getAttribute === "function" ? v.getAttribute("src") : null) || v.currentSrc || v.src;
              const src = (rawSrc || "").trim().replace(/&amp;/g, "&");
              if (src && !isStaticShowcaseAsset(src) && isValidFlowVideoUrl(src)) {
                const vidId = mediaIdFromVideoUrl(src);
                if (vidId) discoveredVideoUrlsById.set(vidId, src);
                const isFlowProjectVideo = /^https:\/\/flow-content\.google\/video\//i.test(src) || /^https:\/\/flow\.google\.com\/asb\//i.test(src);
                const inVideoTile = typeof v.closest === "function" ? !!(v.closest("flow-video-tile") || (v.closest("flow-grid-tile-container") && !v.closest("flow-image-tile"))) : true;
                if (vidId && boundMediaIds.length > 0 && boundMediaIds.includes(vidId)) {
                  console.log(`[Batch] 🎯 DOM 视频匹配到当前任务 boundMediaId=${vidId}: ${src.substring(0, 80)}`);
                  isVideoGenerated = true;
                  targetVideoUrl = src;
                  if (!binding.readyIds.includes(vidId)) binding.readyIds.push(vidId);
                  binding.urls = binding.urls || {};
                  binding.urls[vidId] = src;
                  break;
                } else if (vidId && (!binding.readyIds || binding.readyIds.length === 0) && !wasVideoSeen(src, v) && isFlowProjectVideo && inVideoTile) {
                  console.log(`[Batch] 🎯 DOM 发现提交后新生成的 Flow 视频 (mediaId=${vidId})，自动关联绑定到当前任务: ${src.substring(0, 80)}`);
                  binding.mediaIds = Array.isArray(binding.mediaIds) ? binding.mediaIds : [];
                  if (!binding.mediaIds.includes(vidId)) binding.mediaIds.push(vidId);
                  if (!binding.readyIds.includes(vidId)) binding.readyIds.push(vidId);
                  binding.urls = binding.urls || {};
                  binding.urls[vidId] = src;
                  await saveState();
                  isVideoGenerated = true;
                  targetVideoUrl = src;
                  break;
                }
              }
            }
          }

          // 5. 视频生成就绪后，调度自动下载
          if (isVideoGenerated && targetVideoUrl) {
            failDetectedAt = 0;
            failDetectedReason = "";
            if (task.downloadIds?.[lIdx]) {
              downloadTriggered = true;
            } else if (!downloadTriggered && !(Array.isArray(task.downloaded) && task.downloaded[lIdx])) {
              console.log("[Batch] 🚀 当前任务视频已就绪，发起自动下载:", targetVideoUrl.substring(0, 80));
              const dlOk = await triggerAutoDownload(targetVideoUrl, mediaIdFromVideoUrl(targetVideoUrl));
              console.log("[Batch] triggerAutoDownload 执行结果:", dlOk);
              if (dlOk || task.downloadIds?.[lIdx]) {
                downloadTriggered = true;
                if (task.status?.[lIdx] === "success" && Array.isArray(task.downloaded) && task.downloaded[lIdx]) {
                  isTaskCompleted = true;
                  break;
                }
                updateLineStatus(rIdx, lIdx, "generating", `视频已就绪，已发起下载，正在等待保存文件 (${Math.round(waitedSec)}s)...`);
              }
            }
          } else {
            // 5.5 失败卡片 / RPC 错误快速收口检测：一旦 Flow 明确提示失败（异常活动 / 致命错误 / 政策违规等），仅确认等待 failFastSec(单窗并发5秒) 后立即结束本条！
            if (!downloadTriggered && !task.downloaded[lIdx] && !thumbFirstSeenAt) {
              const rpcFail = window.currentProcess?.rpcFailure || null;
              const domFail = detectNewFlowFailure(preSubmitFailSnap);
              if (rpcFail || domFail) {
                if (!failDetectedAt) {
                  failDetectedAt = Date.now();
                  failDetectedReason = String((rpcFail?.reason || domFail?.reason || "Flow 提示生成失败"))
                    .replace(/\s+/g, " ")
                    .trim()
                    .slice(0, 72);
                  console.warn(`[Batch] ⚠️ 检测到 Flow 提示失败 (${failDetectedReason})，确认等待 ${failFastSec}s 后自动结束本条任务...`);
                }
              }
              if (failDetectedAt > 0) {
                const failElapsed = (Date.now() - failDetectedAt) / 1000;
                if (failElapsed >= failFastSec) {
                  console.warn(`[Batch] ❌ Flow 失败确认等待已满 ${failFastSec}s (${failDetectedReason})，立即结束本条并流转下一任务`);
                  updateLineStatus(rIdx, lIdx, "failed", `Flow 提示失败（${failDetectedReason}），已等待 ${failFastSec}s 自动跳过`);
                  failedFastOrTimedOut = true;
                  break;
                }
              }
            }

            if (!task.downloaded[lIdx]) {
              let waitHint;
              if (failDetectedAt > 0) {
                const remainFail = Math.max(1, Math.ceil(failFastSec - (Date.now() - failDetectedAt) / 1000));
                waitHint = `⚠️ Flow 提示失败（${failDetectedReason}），确认等待 ${remainFail}s 后自动结束...`;
              } else {
                waitHint = boundMediaIds.length > 0 ?
                  `已分配服务端 ID [${boundMediaIds.join(', ')}]，渲染生成中 (${Math.round(waitedSec)}s/${maxWaitSec}s)...` :
                  `正在生成中，已等待 ${Math.round(waitedSec)}s/${maxWaitSec}s (完成后将自动下载)...`;
              }
              updateLineStatus(rIdx, lIdx, "generating", waitHint);
            }
          }

          await delay(failDetectedAt > 0 ? 1000 : 2000);
          waitedSec = (Date.now() - waitStartTime) / 1000;

          // 4. 下载完成严格校验
          if (task.status[lIdx] === "success" && (Array.isArray(task.downloaded) && task.downloaded[lIdx])) {
            isTaskCompleted = true;
            break;
          }
        }



        if (!isTaskCompleted && !isStopRequested && task.status[lIdx] !== "failed") {
          console.warn(`[Batch] 任务生成等待超时 (${maxWaitSec}s)`);
          updateLineStatus(rIdx, lIdx, "failed", `生成或下载超时 (等待超过 ${maxWaitSec} 秒)`);
          failedFastOrTimedOut = true;
        }

        window.currentProcess = null;
        state.activeTasksQueue = [];
        state.taskRecord = {};
        // 清理行内继续的指针，方便下一个任务从 0 行开始跑
        state.currentLineIndex = 0;
        await saveState();

        if (isStopRequested) {
          showToast("用户中断了批量任务！");
          onBatchFinished();
          return;
        }

        // 如果是单任务生成模式，该任务生成并下载完成后立即停止，不等待间隔，不进入下一项
        if (singleRowIndex !== null && typeof singleRowIndex === "number") {
          showToast(`单项任务 #${rIdx + 1} 生成与下载已完成！`);
          onBatchFinished();
          return;
        }

        // 当前任务已完成，立即点击“清除提示”按钮清空上一个任务的图片和描述词，防止残留到下一任务
        await clearFlowPromptBox(`任务 #${rIdx + 1} 已完成，清除上一任务图片与描述词`);

        // 若已是本批次最后一条，或当前条已触发失败快速跳过/90s超时，无需再白等额外间隔，直接流转下一任务或收尾关窗
        const hasMoreLinesOrRows = (rIdx + 1 < endRow);
        if (!hasMoreLinesOrRows) {
          console.log(`[Batch] 已完成当前批次最后一条任务，跳过冗余间隔延时`);
          continue;
        }
        if (failedFastOrTimedOut) {
          console.log(`[Batch] 当前任务已快速失败/超时跳过，立即流转下一任务`);
          await clearFlowPromptBox("进入下一任务前二次确认清空");
          continue;
        }

        // 任务下载完成后的批量间隔延时 (严格按照规则设置或当前设定执行停顿，基于绝对时间戳保证失焦/后台准确走完)
        const baseInterval = (task.interval !== undefined && task.interval !== null && !isNaN(Number(task.interval)))
          ? Number(task.interval)
          : (state.settings.interval !== undefined ? Number(state.settings.interval) : 5);
        const intervalSec = Math.max(0, baseInterval);
        const intervalRand = (task.interval !== undefined && task.interval !== null)
          ? 0
          : Math.max(0, Number(state.settings.intervalRandom) || 0);
        const waitTime = Math.round(intervalSec + Math.random() * intervalRand);
        if (waitTime > 0) {
          const targetEndTime = Date.now() + waitTime * 1000;
          console.log(`[Batch] 当前任务已完成，等待间隔延迟: ${waitTime} 秒后进入下一项`);

          while (Date.now() < targetEndTime) {
            if (isStopRequested) break;
            const remainingSec = Math.max(1, Math.round((targetEndTime - Date.now()) / 1000));
            showToast(`当前视频已完成！将在 ${remainingSec} 秒后开始下一个任务...`, 1500);
            await delay(1000);
          }
        } else {
          console.log(`[Batch] 当前任务已完成，间隔设置为 0 秒，立即进入下一项`);
        }

        // 倒计时结束，在流转进入下一项前再次清理可能残留的遮罩与提示词内容
        await clearFlowPromptBox("进入下一任务前二次确认清空");
      }
    }

    // 固定等待模式收尾：等待所有已提交但未完成的在途任务生成并下载完成（避免提前关窗丢片）
    if (useFixedWaitMode && inFlightEntries.length > 0 && !isStopRequested) {
      while (!isStopRequested) {
        let pendingCnt = 0;
        for (const ent of inFlightEntries) {
          if (!ent.done) {
            try { await pollSingleInFlightEntry(ent); } catch (_) {}
            if (!ent.done) pendingCnt++;
          }
        }
        if (pendingCnt === 0) break;
        showToast(`⏩ 全部已提交！正在等待剩余 ${pendingCnt} 个在途视频下载完成...`, 2000);
        await delay(2000);
      }
    }

    if (singleRowIndex !== null && typeof singleRowIndex === "number") {
      showToast(`单项任务执行已完成！`);
    } else {
      showToast("所有队列任务的批量生成提交已完成！");
    }
    onBatchFinished();
  }

  function stopBatch() {
    isStopRequested = true;
    disableTabKeepAlive();
    state.isRunning = false;
    saveState();
    showToast("正在停止队列，已提交到 Flow 的生成不会取消...");
  }

  function onBatchFinished() {
    disableTabKeepAlive();
    
    state.isRunning = false;
    state.currentIndex = 0;
    state.currentLineIndex = 0;
    state.retryCount = 0;
    
    document.getElementById("btn-start-batch").style.setProperty("display", "inline-flex", "important");
    document.getElementById("btn-stop-batch").style.setProperty("display", "none", "important");
    
    window.currentProcess = null;
    state.activeTasksQueue = [];
    state.taskRecord = {};
    sendToExtension("clearActiveTask", {});
    saveState();
  }

  // ----------------------------------------------------
  // 自动化参数同步：模式、视频类型(帧/素材)、尺寸比例、分辨率、输出数量、时长
  // ----------------------------------------------------
  function durationError(message) {
    const error = new Error(message);
    error.configurationError = true;
    return error;
  }

  function _isFlowElementShown(el) {
    if (!el || el.isConnected === false || el.hidden || el.hasAttribute?.("hidden")) return false;
    if (typeof fcIsVisible === "function") return fcIsVisible(el);
    return el.offsetParent !== null;
  }

  function _isFlowAgentControl(el) {
    if (!el) return false;
    if (el.closest?.("flow-agent-mode-switch, .agent-footer-actions")) return true;
    if (el.classList?.contains?.("agent-action-button")) return true;
    const lbl = [el.getAttribute?.("aria-label") || "", el.getAttribute?.("title") || ""].join(" ");
    return /(智能体|智慧體|\bflow\s*agent\b|\bagent\s*settings?\b)/i.test(lbl);
  }

  // 定位 Google Flow 底部提示词框的「Flow 智能体」模式开关按钮（绝不误点「智能体设置」settings_2）
  function findFlowAgentSwitchButton() {
    const excludePlugin = (b) => b && !b.closest?.("#flow-batch-overlay, #flow-import-dialog");
    const primary = Array.from(document.querySelectorAll("flow-agent-mode-switch button")).filter(excludePlugin);
    if (primary.length) {
      return primary.find(_isFlowElementShown) || primary[0];
    }
    const fallback = Array.from(
      document.querySelectorAll(
        "button.switch[aria-pressed], button[aria-label*='Flow 智能体'], button[aria-label*='Flow 智慧體'], button[aria-label*='Flow Agent' i]"
      )
    ).filter((b) => {
      if (!excludePlugin(b)) return false;
      const aria = b.getAttribute?.("aria-label") || "";
      if (/(设置|設定|settings)/i.test(aria)) return false;
      return true;
    });
    if (fallback.length) {
      return fallback.find(_isFlowElementShown) || fallback[0];
    }
    return null;
  }

  function isFlowAgentModeOn(btn) {
    if (!btn) return false;
    const ap = btn.getAttribute?.("aria-pressed");
    if (ap === "true") return true;
    if (ap === "false") return false;
    if (btn.classList?.contains?.("checked")) return true;
    if (btn.querySelector?.(".handle.checked")) return true;
    const icons = Array.from(btn.querySelectorAll?.("mat-icon, .google-symbols") || [])
      .map(ic => (ic.textContent || "").trim());
    if (icons.includes("spark")) return true;
    if (icons.includes("spark_off")) return false;
    return false;
  }

  async function ensureFlowAgentModeOff({ maxWaitMs = 4500, probeWaitMs = 0 } = {}) {
    if (typeof isVidsPage === "function" && isVidsPage()) {
      return { wasOn: false, closed: false, skipped: true };
    }
    let btn = findFlowAgentSwitchButton();
    if (!btn && probeWaitMs > 0) {
      const probeDeadline = Date.now() + Math.max(0, Number(probeWaitMs) || 0);
      while (Date.now() < probeDeadline) {
        await delay(150);
        btn = findFlowAgentSwitchButton();
        if (btn) break;
        if (findFlowSettingsTriggerButton() || document.querySelector("flow-ingredient-bar")) break;
      }
    }
    if (!btn || !isFlowAgentModeOn(btn)) {
      return { wasOn: false, closed: false };
    }

    console.log("[FlowUI] 🤖 检测到「Flow 智能体」处于开启状态，正在自动关闭以恢复常规生成界面...");
    let clicks = 0;
    let lastClickAt = 0;
    const clickSwitch = (targetBtn) => {
      try { targetBtn.click(); } catch (_) {}
      clicks += 1;
      lastClickAt = Date.now();
    };
    clickSwitch(btn);

    const deadline = Date.now() + Math.max(1200, Number(maxWaitMs) || 4500);
    while (Date.now() < deadline) {
      await delay(150);
      // Angular 切换智能体模式会销毁旧的 flow-agent-mode-switch 并挂载新节点，必须重新查询 DOM
      const curBtn = findFlowAgentSwitchButton();
      const stillOn = curBtn ? isFlowAgentModeOn(curBtn) : !!document.querySelector(".agent-footer-actions");
      const normalReady = !!findFlowSettingsTriggerButton() || !!document.querySelector("flow-ingredient-bar");
      if (!stillOn && (normalReady || !curBtn)) {
        await delay(350);
        console.log("[FlowUI] ✅ 已自动关闭「Flow 智能体」，常规生成界面已就绪");
        return { wasOn: true, closed: true };
      }
      if (stillOn && curBtn && clicks < 2 && (Date.now() - lastClickAt) >= 1200) {
        console.log("[FlowUI] 🔁 「Flow 智能体」仍开启，重试点击关闭...");
        clickSwitch(curBtn);
      }
    }

    const finalBtn = findFlowAgentSwitchButton();
    const finalOff = finalBtn ? !isFlowAgentModeOn(finalBtn) : !document.querySelector(".agent-footer-actions");
    if (finalOff) {
      await delay(250);
      console.log("[FlowUI] ✅ 已自动关闭「Flow 智能体」");
      return { wasOn: true, closed: true };
    }
    console.warn("[FlowUI] ⚠️ 自动关闭「Flow 智能体」超时，当前可能仍处于智能体模式");
    return { wasOn: true, closed: false };
  }

  function findFlowSettingsTriggerButton() {
    const direct = Array.from(document.querySelectorAll("button.settings-trigger-button")).find(_isFlowElementShown);
    if (direct) return direct;
    const isRejectedCreditOrWarningBtn = (btn) => {
      if (!btn || !_isFlowElementShown(btn) || _isFlowAgentControl(btn)) return true;
      const iconText = Array.from(btn.querySelectorAll("mat-icon, .google-symbols"))
        .map(ic => (ic.textContent || "").trim())
        .join(" ");
      const combined = [
        btn.textContent || "",
        btn.getAttribute?.("aria-label") || "",
        btn.getAttribute?.("title") || "",
        btn.className || "",
        iconText,
      ].join(" ");
      return /(error|error_outline|warning|priority_high|report|credit|积分|点数|點數|不足|upgrade|升级|升級|volume_off|volume_up|mic_off|mute|静音|靜音|智能体|智慧體|\bagent\b)/i.test(combined);
    };
    const isLikelySummaryBtn = (btn) => {
      if (!btn || isRejectedCreditOrWarningBtn(btn)) return false;
      const txt = [btn.textContent || "", btn.getAttribute?.("aria-label") || ""].join(" ");
      return /(视频|影片|图片|圖片|video|image|720p|360p|1080p|x[1-4]|秒|设置|設定|settings)/i.test(txt);
    };
    const submitBtns = Array.from(document.querySelectorAll("div.submit-controls button:not(.generate-icon-button)"))
      .filter(b => _isFlowElementShown(b) && !_isFlowAgentControl(b));
    const preferredSummaryBtn = submitBtns.find(isLikelySummaryBtn);
    if (preferredSummaryBtn) return preferredSummaryBtn;
    const cleanBtn = submitBtns.find(b => !isRejectedCreditOrWarningBtn(b));
    if (cleanBtn) return cleanBtn;
    const ariaFallback = Array.from(
      document.querySelectorAll("button[aria-label*='设置'], button[aria-label*='設定'], button[aria-label*='Settings' i]")
    ).find(b => _isFlowElementShown(b) && !_isFlowAgentControl(b));
    return ariaFallback || null;
  }

  let lastObservedFlowPanelInfo = {
    modelText: "",
    creditCost: null,
    hasDurationControl: null,
    fixedDurationSec: null,
    ts: 0,
  };

  function readFlowCreditCostFromOverlay(overlay) {
    try {
      const root = overlay || document.querySelector(".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay");
      if (!root) return null;
      const costEl = root.querySelector("flow-credit-cost-label, .settings-credit-cost, .credit-cost-label");
      if (!costEl) return null;
      const txt = String(costEl.textContent || "").replace(/,/g, "").replace(/\s+/g, " ").trim();
      if (!txt) return null;
      const m = txt.match(/(\d+)\s*(?:个|個)?\s*(?:点数|點數|积分|積分|credits?|points?)/i) || txt.match(/(\d+)/);
      if (m) {
        const n = parseInt(m[1], 10);
        if (Number.isFinite(n) && n >= 0 && n <= 10000) return n;
      }
      if (/免费|免費|\bfree\b/i.test(txt)) return 0;
    } catch (_) {}
    return null;
  }

  function readDescribedByTooltipText(el) {
    if (!el || typeof el.getAttribute !== "function") return "";
    const parts = [];
    const seen = new Set();
    const collectFrom = (node) => {
      if (!node || typeof node.getAttribute !== "function") return;
      const aria = node.getAttribute("aria-label") || "";
      const title = node.getAttribute("title") || "";
      if (aria) parts.push(aria);
      if (title) parts.push(title);
      const db = node.getAttribute("aria-describedby") || "";
      for (const id of db.split(/\s+/)) {
        if (!id || seen.has(id)) continue;
        seen.add(id);
        const tipEl = typeof document.getElementById === "function" ? document.getElementById(id) : null;
        if (tipEl && tipEl.textContent) parts.push(String(tipEl.textContent).trim());
      }
    };
    collectFrom(el);
    if (el.parentElement) collectFrom(el.parentElement);
    return parts.join(" ").replace(/\s+/g, " ").trim();
  }

  function detectInsufficientCreditsWarning() {
    const promptRoot = document.querySelector("flow-prompt-box, .base-prompt-box, .prompt-box-container, .prompt-box");
    if (!promptRoot) return false;
    const rootText = String(promptRoot.textContent || "");
    const creditWarnRe = /积分不足|點數不足|点数不足|余额不足|餘額不足|not enough credits|insufficient credits|out of credits/i;
    if (creditWarnRe.test(rootText)) {
      return true;
    }
    const genBtn = typeof findFlowGenerateButton === "function" ? findFlowGenerateButton() : null;
    const genMissingOrDisabled = !genBtn || genBtn.disabled || genBtn.hasAttribute?.("disabled") ||
      genBtn.getAttribute?.("aria-disabled") === "true" ||
      genBtn.classList?.contains("mat-mdc-button-disabled") ||
      genBtn.classList?.contains("flow-icon-button-disabled");
    if (genMissingOrDisabled) {
      if (genBtn) {
        const genTip = readDescribedByTooltipText(genBtn);
        if (creditWarnRe.test(genTip)) return true;
      }
      const submitControls = promptRoot.querySelector("div.submit-controls") || promptRoot;
      const iconOrBtns = Array.from(submitControls.querySelectorAll("mat-icon, .google-symbols, button, [role='button']"));
      for (const el of iconOrBtns) {
        if (typeof fcIsVisible === "function" && !fcIsVisible(el)) continue;
        const icons = el.matches?.("mat-icon, .google-symbols")
          ? [el]
          : Array.from(el.querySelectorAll?.("mat-icon, .google-symbols") || []);
        const hasWarnIcon = icons.some(ic => /^(error|error_outline|warning|priority_high|report)$/i.test((ic.textContent || "").trim()));
        if (hasWarnIcon) return true;
        const label = [el.getAttribute?.("aria-label") || "", el.getAttribute?.("title") || "", readDescribedByTooltipText(el)].join(" ");
        if (/积分不足|点数不足|點數不足|not enough credits|insufficient credits|out of credits/i.test(label)) return true;
        if (/积分|点数|點數|credit|不足|warning|error/i.test(el.getAttribute?.("aria-label") || "")) return true;
      }
    }
    return false;
  }

  function findFlowDurationSlider() {
    const overlay = document.querySelector(".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay");
    if (!overlay) return null;
    const host = overlay.querySelector("flow-duration-slider, .duration-slider-section, [class*='duration-slider']");
    const input =
      host?.querySelector('input[type="range"]') ||
      overlay.querySelector('mat-slider.duration-slider input[type="range"], mat-slider input[type="range"][aria-label*="时长"], mat-slider input[type="range"][aria-label*="時長"], mat-slider input[type="range"][aria-label*="duration" i], mat-slider input[type="range"], input[type="range"]');
    if (!input) return null;
    const sliderEl = input.closest("mat-slider") || host || overlay;
    const valueLabelEl = () =>
      (host || overlay).querySelector(".duration-slider-value, [class*='duration-slider-value']");
    return { overlay, host: host || sliderEl, sliderEl, input, valueLabelEl };
  }

  function findDurationGroup() {
    const overlay = document.querySelector(".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay");
    if (!overlay) return null;
    const isDurText = txt => /^\s*\d+\s*(秒|s|sec|seconds?)(?:\b|\s|\(|（|$)/i.test(String(txt || "").trim());
    const groups = Array.from(overlay.querySelectorAll(
      "flow-toggles[aria-label], mat-button-toggle-group[aria-label], [role='radiogroup'][aria-label], [role='group'][aria-label], select[aria-label], flow-toggles, mat-button-toggle-group, [role='radiogroup'], [role='group']"
    ));
    const byAria = groups.find(group => /时长|時長|秒数|秒數|长度|長度|duration|length/i.test(group.getAttribute("aria-label") || ""));
    if (byAria) return byAria;
    const byBtns = groups.find(group => {
      const btns = Array.from(group.querySelectorAll("mat-button-toggle, [role='radio'], [role='tab'], option, button"));
      const durBtns = btns.filter(b => isDurText(b.textContent || ""));
      return durBtns.length >= 2;
    });
    if (byBtns) return byBtns;
    // 兜底：若 Veo 3.1 Lite 的 4秒/6秒/8秒 按钮直接包在普通容器 div 下
    const looseBtns = Array.from(overlay.querySelectorAll("mat-button-toggle, [role='radio'], button")).filter(b => isDurText(b.textContent || ""));
    if (looseBtns.length >= 2) {
      const parentCounts = new Map();
      for (const b of looseBtns) {
        const p = b.parentElement;
        if (p && p !== overlay) parentCounts.set(p, (parentCounts.get(p) || 0) + 1);
      }
      for (const [p, cnt] of parentCounts.entries()) {
        if (cnt >= 2) return p;
      }
      return overlay;
    }
    return null;
  }

  async function applyFlowDurationSlider(sliderInfo, wantSeconds) {
    const num = (v, fb) => {
      if (v === null || v === undefined || v === "") return fb;
      const n = Number(v);
      return Number.isFinite(n) ? n : fb;
    };
    const parseSecText = (txt) => {
      const m = String(txt || "").trim().match(/(\d+(?:\.\d+)?)/);
      return m ? Number(m[1]) : NaN;
    };
    const readSliderIndex = (inp, minV, maxV) => {
      if (!inp) return NaN;
      const ariaNow = inp.getAttribute("aria-valuenow");
      const ariaTxt = String(inp.getAttribute("aria-valuetext") || "").trim();
      const vAttr = inp.value;
      const nVal = num(vAttr, NaN);
      const nAriaNow = num(ariaNow, NaN);
      const nAriaTxt = parseSecText(ariaTxt);
      const ariaTxtHasUnit = /(秒|s\b|sec|seconds?)/i.test(ariaTxt);
      const inBounds = (x) => Number.isFinite(x) && x >= minV && x <= maxV;
      // 真实 Flow DOM 中 <input type="range" min="0" max="12" aria-valuetext="3"> 不带 value 属性，HTML5 会把 input.value 设为中位值 "6"；
      // 当 aria-valuetext 为纯数字索引时，必须优先于 input.value 采信！
      if (inBounds(nAriaNow)) return nAriaNow;
      if (!ariaTxtHasUnit && inBounds(nAriaTxt)) return nAriaTxt;
      return Number.isFinite(nVal) ? nVal : NaN;
    };
    const readDisplayedSeconds = (info) => {
      const lbl = info?.valueLabelEl?.();
      const s = parseSecText(lbl?.textContent || "");
      if (Number.isFinite(s)) return Math.round(s);
      const ariaTxt = String(info?.input?.getAttribute?.("aria-valuetext") || "").trim();
      if (/(秒|s\b|sec|seconds?)/i.test(ariaTxt)) {
        const s2 = parseSecText(ariaTxt);
        if (Number.isFinite(s2)) return Math.round(s2);
      }
      if (info?.host && info.host !== info.overlay && typeof info.host.querySelectorAll === "function") {
        for (const el of info.host.querySelectorAll("*")) {
          if (el.children && el.children.length > 0) continue;
          const m = String(el.textContent || "").trim().match(/^\s*(\d+(?:\.\d+)?)\s*(秒|s|sec|seconds?)\s*$/i);
          if (m) return Math.round(Number(m[1]));
        }
      }
      return NaN;
    };
    const readCreditCostHint = (info) => {
      try {
        const root = info?.overlay || document;
        const costEl = root?.querySelector?.("flow-credit-cost-label, .credit-cost-label");
        return String(costEl?.textContent || "").replace(/\s+/g, " ").trim();
      } catch (_) {
        return "";
      }
    };
    const setNativeRangeVal = (inp, val) => {
      const strVal = String(val);
      try { if (typeof inp.focus === "function") inp.focus(); } catch (_) {}
      try {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        if (setter) setter.call(inp, strVal);
        else inp.value = strVal;
      } catch (_) {
        inp.value = strVal;
      }
      try {
        inp.dispatchEvent(new InputEvent("input", { bubbles: true, composed: true, inputType: "insertReplacementText", data: strVal }));
      } catch (_) {
        inp.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
      }
      inp.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
    };
    const getSliderTargetPoint = (info, targetIdx, minV, maxV) => {
      const track =
        info.sliderEl?.querySelector?.(".mdc-slider__track") ||
        info.input ||
        info.sliderEl;
      if (!track || typeof track.getBoundingClientRect !== "function") return null;
      const rect = track.getBoundingClientRect();
      if (!rect || rect.width < 10) return null;
      const span = Math.max(1, maxV - minV);
      const ratio = Math.max(0, Math.min(1, (targetIdx - minV) / span));
      return {
        track,
        cx: rect.left + ratio * rect.width,
        cy: rect.top + rect.height / 2,
      };
    };
    const clickSliderAtIndex = (info, targetIdx, minV, maxV) => {
      const pt = getSliderTargetPoint(info, targetIdx, minV, maxV);
      if (!pt) return { ok: false, cx: 0, cy: 0 };
      const { track, cx, cy } = pt;
      const evInit = { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, button: 0, buttons: 1 };
      // Angular Material 17+ MatSliderThumb 将 pointerdown/mousedown 监听在 <input class="mdc-slider__input"> 上
      const targets = (info.input && info.input !== track) ? [info.input, track] : [track];
      for (const tgt of targets) {
        if (!tgt || typeof tgt.dispatchEvent !== "function") continue;
        try { if (typeof tgt.focus === "function") tgt.focus(); } catch (_) {}
        try {
          if (typeof PointerEvent === "function") {
            tgt.dispatchEvent(new PointerEvent("pointerdown", { ...evInit, pointerId: 1, pointerType: "mouse", isPrimary: true }));
            tgt.dispatchEvent(new PointerEvent("pointermove", { ...evInit, pointerId: 1, pointerType: "mouse", isPrimary: true }));
          }
        } catch (_) {}
        tgt.dispatchEvent(new MouseEvent("mousedown", evInit));
        try {
          if (typeof PointerEvent === "function") {
            window.dispatchEvent(new PointerEvent("pointerup", { ...evInit, buttons: 0, pointerId: 1, pointerType: "mouse", isPrimary: true }));
          }
        } catch (_) {}
        window.dispatchEvent(new MouseEvent("mouseup", { ...evInit, buttons: 0 }));
        tgt.dispatchEvent(new MouseEvent("click", { ...evInit, buttons: 0 }));
      }
      return { ok: true, cx, cy };
    };

    const inp0 = sliderInfo.input;
    const min = num(inp0.getAttribute("min") ?? inp0.min, 0);
    const max = num(inp0.getAttribute("max") ?? inp0.max, 12);
    const step = num(inp0.getAttribute("step") ?? inp0.step, 1) || 1;

    const initSec = readDisplayedSeconds(sliderInfo);
    const initIdx = readSliderIndex(inp0, min, max);
    // Omni 1.2 的 <flow-duration-slider> 使用离散索引 0..7 (3..10s) 或 0..12 (3..15s)；动态由当前显示秒数与当前索引推算偏移量
    let offset = 0;
    if (Number.isFinite(initSec) && Number.isFinite(initIdx)) {
      offset = Math.round(initSec - initIdx);
    } else if (min === 0 && max >= 5 && max <= 15) {
      offset = 3;
    }

    const minSec = Math.round(min + offset);
    const maxSec = Math.round(max + offset);
    let effectiveTarget = Math.round(wantSeconds);
    if (effectiveTarget < minSec) {
      console.warn(`[FlowUI] 目标时长 ${wantSeconds}s 低于滑块最小值 ${minSec}s，已自动调整为 ${minSec}s`);
      effectiveTarget = minSec;
    } else if (effectiveTarget > maxSec) {
      console.warn(`[FlowUI] 目标时长 ${wantSeconds}s 超过滑块最大值 ${maxSec}s，已自动调整为 ${maxSec}s`);
      effectiveTarget = maxSec;
    }

    const logConfirmed = (sec, tag = "") => {
      const creditHint = readCreditCostHint(sliderInfo);
      const extra = [tag, creditHint].filter(Boolean).join(" | ");
      console.log(`[FlowUI] ✅ Flow 时长滑块已确认为 ${sec} 秒${extra ? ` (${extra})` : ""}`);
    };

    if (Number.isFinite(initSec) && initSec === effectiveTarget) {
      logConfirmed(effectiveTarget, `范围 ${minSec}-${maxSec}s`);
      return effectiveTarget;
    }

    const desiredIdx = Math.max(min, Math.min(max, Math.round((effectiveTarget - offset) / step) * step));
    console.log(`[FlowUI] 🎚️ 调整 Flow 时长滑块: 当前=${initSec}s(idx=${initIdx}) -> 目标=${effectiveTarget}s(idx=${desiredIdx}, 范围=${minSec}-${maxSec}s)`);

    // 策略 1: 直接写入原生 range value 并派发 input + change
    setNativeRangeVal(inp0, desiredIdx);
    await delay(140);
    let fresh = findFlowDurationSlider() || sliderInfo;
    let curSec = readDisplayedSeconds(fresh);
    if (curSec === effectiveTarget) {
      logConfirmed(curSec, "原生赋值");
      return curSec;
    }

    // 策略 2: 模拟指针点击 <input>/轨道目标比例位置（兼容 Angular Material MDC Slider 指针驱动）
    clickSliderAtIndex(fresh, desiredIdx, min, max);
    await delay(160);
    fresh = findFlowDurationSlider() || sliderInfo;
    curSec = readDisplayedSeconds(fresh);
    if (curSec === effectiveTarget) {
      logConfirmed(curSec, "轨道点击");
      return curSec;
    }

    // 策略 3: 闭环键盘逐格微调（ArrowLeft / ArrowRight 触发原生 mat-slider 步进并实时校验 .duration-slider-value）
    const maxSteps = Math.max(15, Math.round((max - min) / step) + 4);
    for (let s = 0; s < maxSteps; s++) {
      if (isStopRequested) throw durationError("任务已停止");
      fresh = findFlowDurationSlider() || sliderInfo;
      curSec = readDisplayedSeconds(fresh);
      if (curSec === effectiveTarget) {
        logConfirmed(curSec, "键盘步进校准");
        return curSec;
      }
      if (!Number.isFinite(curSec)) break;
      const dir = curSec < effectiveTarget ? 1 : -1;
      const curI = readSliderIndex(fresh.input, min, max);
      const nextI = Number.isFinite(curI)
        ? Math.max(min, Math.min(max, curI + dir * step))
        : desiredIdx;
      try { if (typeof fresh.input.focus === "function") fresh.input.focus(); } catch (_) {}
      const keyName = dir > 0 ? "ArrowRight" : "ArrowLeft";
      const keyCode = dir > 0 ? 39 : 37;
      fresh.input.dispatchEvent(new KeyboardEvent("keydown", { key: keyName, code: keyName, keyCode, which: keyCode, bubbles: true, cancelable: true }));
      setNativeRangeVal(fresh.input, nextI);
      fresh.input.dispatchEvent(new KeyboardEvent("keyup", { key: keyName, code: keyName, keyCode, which: keyCode, bubbles: true }));
      await delay(90);
    }

    // 策略 4: CDP 硬件级鼠标点击 (isTrusted=true)，带最多 3 次闭环微调
    if (typeof sendToExtension === "function") {
      try {
        for (let cdpTry = 0; cdpTry < 4; cdpTry++) {
          if (isStopRequested) throw durationError("任务已停止");
          fresh = findFlowDurationSlider() || sliderInfo;
          curSec = readDisplayedSeconds(fresh);
          if (curSec === effectiveTarget) {
            logConfirmed(curSec, "CDP 硬件点击");
            return curSec;
          }
          const span = Math.max(1, max - min);
          const curI = readSliderIndex(fresh.input, min, max);
          let aimIdx = desiredIdx;
          if (cdpTry > 0 && Number.isFinite(curSec) && Number.isFinite(curI)) {
            aimIdx = Math.max(min, Math.min(max, desiredIdx + (desiredIdx - curI)));
          }
          const pt = getSliderTargetPoint(fresh, aimIdx, min, max);
          if (!pt) break;
          await sendToExtension("nativeClick", { x: Math.round(pt.cx), y: Math.round(pt.cy) });
          await delay(180);
          fresh = findFlowDurationSlider() || sliderInfo;
          curSec = readDisplayedSeconds(fresh);
          if (curSec === effectiveTarget) {
            logConfirmed(curSec, cdpTry === 0 ? "CDP 硬件点击" : `CDP 硬件微调#${cdpTry}`);
            return curSec;
          }
          if (!Number.isFinite(curSec) || Math.abs(curSec - effectiveTarget) > span) break;
        }
      } catch (cdpErr) {
        if (cdpErr && cdpErr.configurationError) throw cdpErr;
        console.warn("[FlowUI] CDP 滑块点击异常:", cdpErr);
      }
    }

    fresh = findFlowDurationSlider() || sliderInfo;
    const finalSec = readDisplayedSeconds(fresh);
    if (finalSec === effectiveTarget) {
      logConfirmed(finalSec);
      return finalSec;
    }
    throw durationError(`调整 Flow 时长滑块后未能确认选中 ${effectiveTarget} 秒（当前显示：${Number.isFinite(finalSec) ? finalSec + " 秒" : "未识别"}），已阻止生成`);
  }

  async function applyDurationSetting(value, videoModel = "") {
    const target = normalizeDuration(value);
    if (target == null) return;
    let slider = null;
    let group = null;
    const getOpenSettingsPanel = () => {
      const nodes = Array.from(document.querySelectorAll(
        ".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay"
      ));
      return nodes.find(el => el && el.isConnected !== false) || null;
    };
    const panelInitial = getOpenSettingsPanel();
    const initialModelText = String(panelInitial?.querySelector?.(".model-select-trigger-content")?.textContent || "");
    const initialIsOmni = /omni/i.test(String(videoModel || "")) || /omni/i.test(initialModelText);
    // 普通号（非 Ultra）下的 Veo 3.1 - Lite 设置面板已直接渲染「输出数量 + 消耗 10 个点数」且无时长控件，仅短暂复核 3 次（~450ms）避免白等 2 秒
    const initialNonOmniPanelSettled = Boolean(
      !initialIsOmni &&
      panelInitial &&
      (panelInitial.querySelector("flow-credit-cost-label, .settings-credit-cost") ||
       panelInitial.querySelector('flow-toggles[aria-label="输出数量"], flow-toggles[aria-label*="Outputs" i]'))
    );
    const maxAttempts = initialNonOmniPanelSettled ? 3 : 10;
    const pollMs = initialNonOmniPanelSettled ? 150 : 200;
    for (let attempt = 0; attempt < maxAttempts; attempt++) {
      slider = findFlowDurationSlider();
      if (slider) break;
      group = findDurationGroup();
      if (group) break;
      if (isStopRequested) throw durationError("任务已停止");
      await delay(pollMs);
    }
    const panelNow = getOpenSettingsPanel();
    const observedCost = readFlowCreditCostFromOverlay(panelNow);
    const observedModelText = String(panelNow?.querySelector?.(".model-select-trigger-content")?.textContent || initialModelText || "").replace(/arrow_drop_down/gi, "").trim();
    if (slider) {
      const confirmedSec = await applyFlowDurationSlider(slider, target);
      lastObservedFlowPanelInfo = {
        modelText: observedModelText,
        creditCost: readFlowCreditCostFromOverlay(panelNow) ?? observedCost,
        hasDurationControl: true,
        fixedDurationSec: null,
        ts: Date.now(),
      };
      return confirmedSec;
    }
    if (!group) {
      if (panelNow) {
        const isOmniModel = /omni/i.test(String(videoModel || "")) || /omni/i.test(observedModelText);
        if (!isOmniModel) {
          const summaryBtn = typeof findFlowSettingsTriggerButton === "function" ? findFlowSettingsTriggerButton() : null;
          const summaryTxt = String(summaryBtn?.textContent || "");
          const fixedMatch = summaryTxt.match(/(\d+)\s*(?:秒|s\b)/i);
          const fixedSec = fixedMatch ? parseInt(fixedMatch[1], 10) : 8;
          lastObservedFlowPanelInfo = {
            modelText: observedModelText || String(videoModel || ""),
            creditCost: observedCost,
            hasDurationControl: false,
            fixedDurationSec: Number.isFinite(fixedSec) ? fixedSec : 8,
            ts: Date.now(),
          };
          const costNote = observedCost != null ? `，页面计费=${observedCost}积分` : "";
          console.log(`[FlowUI] ℹ️ 当前账号模型「${observedModelText || videoModel || "Veo 3.1 - Lite"}」为固定时长模式（${lastObservedFlowPanelInfo.fixedDurationSec}秒${costNote}，无时长选择器），跳过 ${target} 秒切换`);
          return lastObservedFlowPanelInfo.fixedDurationSec;
        }
        const summaryBtn = findFlowSettingsTriggerButton();
        const summaryTxt = String(summaryBtn?.textContent || "");
        if (new RegExp(`(?:^|\\D)${target}\\s*(?:秒|s\\b)`, "i").test(summaryTxt)) {
          console.log(`[FlowUI] ✅ 设置按钮摘要已确认目标时长 ${target} 秒`);
          return target;
        }
        const controlsDiag = Array.from(panelNow.querySelectorAll("input, mat-slider, flow-toggles, [role='slider'], [role='radiogroup'], select"))
          .slice(0, 12)
          .map(el => `${(el.tagName || "").toLowerCase()}${el.className ? "." + String(el.className).trim().split(/\s+/).slice(0, 2).join(".") : ""}[type=${el.getAttribute?.("type") || ""},aria=${el.getAttribute?.("aria-label") || ""}]`)
          .join("; ");
        console.warn(`[FlowUI] ❌ Omni 设置面板未识别到时长控件，控件摘要: ${controlsDiag || "无"}`);
        throw durationError(`Omni 1.2 设置面板中未找到时长滑块/选项，无法确认 ${target} 秒（已阻止生成以免按旧时长误扣积分），请检查 Flow 设置面板`);
      }
      throw durationError(`找不到视频时长选项，无法确认 ${target} 秒；请检查当前模型的设置面板`);
    }
    const secondsOf = option => {
      try {
        let raw = "";
        if (typeof option.cloneNode === "function" && typeof option.querySelectorAll === "function") {
          const clone = option.cloneNode(true);
          clone.querySelectorAll("mat-icon, .google-symbols").forEach(ic => ic.remove());
          raw = (clone.textContent || "").trim();
        } else {
          raw = String(option.textContent || "").trim();
        }
        const m = raw.match(/^\s*(\d+(?:\.\d+)?)\s*(?:秒|s|sec|seconds?)(?:\b|\s|\(|（|$)/i);
        if (m) {
          const n = Number(m[1]);
          if (Number.isFinite(n) && n > 0) return n;
        }
        return normalizeDuration(raw);
      } catch (_) {
        return null;
      }
    };
    const options = () => {
      const primary = Array.from(group.querySelectorAll("mat-button-toggle, [role='radio'], [role='tab'], option"));
      if (primary.some(item => secondsOf(item) != null)) return primary;
      return Array.from(group.querySelectorAll("button")).filter(item => secondsOf(item) != null);
    };
    const selected = option => {
      if (!option) return false;
      if (option.selected === true) return true;
      const cls = option.classList;
      if (cls && (cls.contains("mat-button-toggle-checked") || cls.contains("selected") || cls.contains("active"))) return true;
      if (option.getAttribute?.("aria-checked") === "true" || option.getAttribute?.("aria-pressed") === "true" || option.getAttribute?.("aria-selected") === "true") return true;
      const innerBtn = option.querySelector?.("button");
      if (innerBtn && (innerBtn.getAttribute?.("aria-checked") === "true" || innerBtn.getAttribute?.("aria-pressed") === "true" || innerBtn.getAttribute?.("aria-selected") === "true")) return true;
      return false;
    };

    let effectiveTarget = target;
    let option = options().find(item => secondsOf(item) === effectiveTarget);
    if (!option) {
      const availableOpts = options().map(item => ({ item, sec: secondsOf(item) })).filter(x => x.sec != null);
      if (availableOpts.length > 0) {
        availableOpts.sort((a, b) => a.sec - b.sec);
        // 离散时长模型（如 Veo 3.1 Lite 4/6/8 秒）优先向上取最接近的可用档位，避免口播被截断；超过最大档位则取最大档位
        const ceilOpt = availableOpts.find(x => x.sec >= target) || availableOpts[availableOpts.length - 1];
        option = ceilOpt.item;
        effectiveTarget = ceilOpt.sec;
        console.warn(`[FlowUI] 当前模型不支持 ${target} 秒，已自动匹配可用时长: ${effectiveTarget} 秒 (可选: ${availableOpts.map(x => x.sec).join("/")})`);
      } else {
        throw durationError(`当前模型不支持 ${target} 秒；可选时长：${options().map(secondsOf).filter(v => v != null).join("、") || "未识别"}`);
      }
    }
    const clickOptionBtn = async (optEl) => {
      if (group.tagName === "SELECT") {
        group.value = optEl.value;
        group.dispatchEvent(new Event("change", { bubbles: true }));
        return;
      }
      const button = optEl.querySelector?.("button") || optEl;
      if (button.disabled || button.getAttribute?.("aria-disabled") === "true") throw durationError(`${effectiveTarget} 秒选项不可用`);
      if (typeof simulateClick === "function") simulateClick(button);
      else button.click();
    };
    if (!selected(option)) {
      await clickOptionBtn(option);
    }
    let cdpTried = false;
    for (let attempt = 0; attempt < 10; attempt++) {
      group = findDurationGroup();
      if (group && options().some(item => secondsOf(item) === effectiveTarget && selected(item))) {
        const panelAfter = getOpenSettingsPanel();
        lastObservedFlowPanelInfo = {
          modelText: observedModelText || String(videoModel || ""),
          creditCost: readFlowCreditCostFromOverlay(panelAfter) ?? observedCost,
          hasDurationControl: true,
          fixedDurationSec: null,
          ts: Date.now(),
        };
        const costNote = lastObservedFlowPanelInfo.creditCost != null ? ` (计费=${lastObservedFlowPanelInfo.creditCost}积分)` : "";
        console.log(`[FlowUI] ✅ Flow 时长按钮已确认为 ${effectiveTarget} 秒${costNote}`);
        return effectiveTarget;
      }
      if (attempt === 3 && !cdpTried && group && typeof sendToExtension === "function") {
        const curOpt = options().find(item => secondsOf(item) === effectiveTarget);
        const btn = curOpt?.querySelector?.("button") || curOpt;
        const rect = btn?.getBoundingClientRect?.();
        if (rect && rect.width > 4 && rect.height > 4) {
          cdpTried = true;
          try {
            await sendToExtension("nativeClick", { x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2) });
          } catch (_) {}
        }
      }
      if (isStopRequested) throw durationError("任务已停止");
      await delay(200);
    }
    throw durationError(`点击后未确认选中 ${effectiveTarget} 秒，已阻止生成`);
  }

  // ----------------------------------------------------
  // 自动切换生成模型 (在设置面板内部操作)
  // ----------------------------------------------------
  const MODEL_DISPLAY_NAMES = {
    "omni_1_2_flash": "Omni 1.2 Flash",
    "omni_1_1_flash": "Omni 1.2 Flash",
    "veo_3_1_lite": "Veo 3.1 - Lite",
    "veo_3_1_lite_ultra": "Veo 3.1 - Lite",
    "veo_3_1_lite_low_priority": "Veo 3.1 - Lite [Lower Priority]",
    "veo-3.1-lite-no-watermark-public": "Veo 3.1 - Lite [Lower Priority]",
    "veo_3_1_lite_no_watermark_public": "Veo 3.1 - Lite [Lower Priority]",
    "veo_3_1_fast": "Veo 3.1 - Fast",
    "veo_3_1_quality": "Veo 3.1 - Quality",
    "veo_fast": "Veo 3.1 - Fast",
    "veo_2": "Veo 2",
    "VIDEO_REFERENCES": "VIDEO_REFERENCES"
  };

  function isModelNameMatch(candidateText, targetDisplayName, targetModelId) {
    if (!candidateText || !targetDisplayName) return false;
    const candLower = candidateText.toLowerCase();
    const targLower = targetDisplayName.toLowerCase();
    // 严格区分普通付费版 (Veo 3.1 - Lite) 与 Ultra 免费低优先级版 (Veo 3.1 - Lite [Lower Priority] / veo-3.1-lite-no-watermark-public)
    const lowPrioRe = /lower\s*priority|low[\s\-_]*priority|no[\s\-_]*watermark|低优先级|低優先|无水印|無水印/i;
    const candIsLowPrio = lowPrioRe.test(candLower);
    const targIsLowPrio = (
      targetModelId === "veo_3_1_lite_low_priority" ||
      targetModelId === "veo-3.1-lite-no-watermark-public" ||
      targetModelId === "veo_3_1_lite_no_watermark_public" ||
      lowPrioRe.test(targLower)
    );
    if (candIsLowPrio !== targIsLowPrio) return false;

    const stripTags = (s) => s
      .replace(/\[.*?\]/g, "")
      .replace(/[()（）]/g, "")
      .replace(/测试版|測試版|beta|arrow_drop_down|check/gi, "")
      .replace(/[\s\-_.]+/g, "")
      .trim();

    const candNorm = stripTags(candLower);
    const targNorm = stripTags(targLower);
    if (!candNorm || !targNorm) return false;
    if (candIsLowPrio && targIsLowPrio && candNorm.includes("veo31") && candNorm.includes("lite")) {
      return true;
    }
    return candNorm === targNorm || candNorm.includes(targNorm) || targNorm.includes(candNorm);
  }

  function findModelTriggerButtonInOverlay(overlay) {
    const isConnectedNode = (n) => !!n && n.isConnected !== false;
    const looksLikeModelBtn = (btn) => {
      if (!isConnectedNode(btn) || btn.getAttribute?.("role") === "menuitem") return false;
      const txt = (btn.textContent || "").replace(/arrow_drop_down/gi, "").trim();
      return /omni\s*1\.\d|veo\s*3\.\d|veo\s*2/i.test(txt);
    };
    const searchRoot = (root) => {
      if (!isConnectedNode(root)) return null;
      // 1) 优先通过 .model-select-trigger-content（最精确，不受其他 mat-mdc-menu-trigger 干扰）
      const contentEl = root.querySelector(".model-select-trigger-content");
      if (contentEl && isConnectedNode(contentEl)) {
        const b = contentEl.closest("button");
        if (isConnectedNode(b)) return b;
      }
      // 2) 通过模型专属 aria-label
      const ariaBtn = root.querySelector(
        'button[aria-label="选择模型系列"], button[aria-label="選取模型系列"], ' +
        'button[aria-label*="模型"], button[aria-label*="model" i]'
      );
      if (isConnectedNode(ariaBtn) && ariaBtn.getAttribute?.("role") !== "menuitem") return ariaBtn;
      // 3) 扫描所有按钮文本包含 Omni 1.2 / Veo 3.1 / Veo 2 的触发按钮（完全免疫 aria-label / class 改名）
      const allBtns = Array.from(root.querySelectorAll("button"));
      const textHit = allBtns.find(looksLikeModelBtn);
      if (textHit) return textHit;
      return null;
    };

    let btn = searchRoot(overlay);
    if (btn) return btn;
    const panelGlobal = Array.from(document.querySelectorAll(
      ".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay"
    )).find(isConnectedNode) || null;
    if (panelGlobal && panelGlobal !== overlay) {
      btn = searchRoot(panelGlobal);
      if (btn) return btn;
    }
    const globalContent = document.querySelector(".model-select-trigger-content");
    if (isConnectedNode(globalContent)) {
      const b = globalContent.closest("button");
      if (isConnectedNode(b)) return b;
    }
    return null;
  }

  function readModelTriggerText(triggerBtn) {
    if (!triggerBtn) return "";
    const span = triggerBtn.querySelector?.(".model-select-trigger-content") || triggerBtn.querySelector?.("span.label");
    return (span?.textContent || triggerBtn.textContent || "").replace(/arrow_drop_down/gi, "").trim();
  }

  function findOpenModelMenuEntries() {
    // 严格定位 Angular Material 模型下拉菜单 (.mat-mdc-menu-content flow-menu-item / [role="menuitem"])，绝不被设置面板里的无关 span.label 干扰
    const containers = Array.from(document.querySelectorAll(
      '.cdk-overlay-container .flow-model-picker-panel .mat-mdc-menu-content, .flow-model-picker-panel .mat-mdc-menu-content, .cdk-overlay-container .mat-mdc-menu-content, .mat-mdc-menu-content, .mat-mdc-menu-panel, .cdk-overlay-container [role="menu"]'
    )).filter(box => box && box.isConnected !== false);
    const seen = new Set();
    const entries = [];
    for (const box of containers) {
      const btns = Array.from(box.querySelectorAll('flow-menu-item button[role="menuitem"], button.mat-mdc-menu-item[role="menuitem"], button[role="menuitem"], [role="menuitem"]'));
      for (const btn of btns) {
        if (!btn || btn.isConnected === false || seen.has(btn)) continue;
        seen.add(btn);
        const labelEl = btn.querySelector("span.label, .item-text .label, .item-text");
        const text = (labelEl?.textContent || btn.textContent || "").replace(/check|arrow_drop_down/gi, "").trim();
        if (!text) continue;
        if (/omni|veo/i.test(text)) {
          entries.push({ btn, text, isSelected: !!btn.closest?.("flow-menu-item.selected") });
        }
      }
    }
    return entries;
  }

  async function clickElementWithCdpFallback(el, useCdp = false) {
    if (!el) return;
    try { el.scrollIntoView?.({ block: "center", inline: "center" }); } catch (_) {}
    if (!useCdp) {
      try {
        if (typeof simulateClick === "function") {
          simulateClick(el);
        } else {
          el.click();
        }
      } catch (_) {
        try { el.click(); } catch (_2) {}
      }
      return;
    }
    if (typeof sendToExtension === "function" && typeof el.getBoundingClientRect === "function") {
      try {
        const rect = el.getBoundingClientRect();
        if (rect && rect.width > 0 && rect.height > 0) {
          await sendToExtension("nativeClick", {
            x: Math.round(rect.left + rect.width / 2),
            y: Math.round(rect.top + rect.height / 2),
          });
          return;
        }
      } catch (e) {
        console.warn("[FlowUI] CDP nativeClick 模型菜单异常:", e);
      }
    }
    try { el.click(); } catch (_) {}
  }

  // 在设置面板内部切换模型 (overlay = flow-prompt-box-settings 面板元素，兼容简中/繁中/英文，带闭环校验与 CDP 兜底)
  async function switchModelInPanel(overlay, targetModelId) {
    const targetDisplayName = MODEL_DISPLAY_NAMES[targetModelId] || targetModelId;
    console.log(`[FlowUI] 🔄 面板内模型切换: 目标="${targetDisplayName}" (ID=${targetModelId})`);

    let triggerBtn = findModelTriggerButtonInOverlay(overlay);
    if (!triggerBtn) {
      console.warn("[FlowUI] ❌ 未找到模型选择按钮，跳过模型切换");
      return false;
    }

    // 1. 读取当前模型名称，若已匹配则无需切换
    const currentModelText = readModelTriggerText(triggerBtn);
    console.log(`[FlowUI] 当前页面模型: "${currentModelText}"`);
    if (isModelNameMatch(currentModelText, targetDisplayName, targetModelId)) {
      console.log(`[FlowUI] ✅ 当前模型已经是 "${currentModelText}"，无需切换`);
      return false;
    }

    console.log(`[FlowUI] ⚠️ 当前模型 "${currentModelText}" ≠ 目标 "${targetDisplayName}"，正在自动切换...`);

    const getLiveSettingsOverlay = () => {
      const nodes = Array.from(document.querySelectorAll(
        ".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay"
      ));
      const connected = nodes.find(el => el && el.isConnected !== false);
      if (connected) return connected;
      return (overlay && overlay.isConnected !== false) ? overlay : null;
    };

    const openDropdownAndGetEntries = async (preferCdp) => {
      let existing = findOpenModelMenuEntries();
      if (existing.length > 0) return existing;
      const liveOv = getLiveSettingsOverlay();
      const freshTrigger = findModelTriggerButtonInOverlay(liveOv) || (triggerBtn && triggerBtn.isConnected !== false ? triggerBtn : null);
      if (!freshTrigger) return [];
      await clickElementWithCdpFallback(freshTrigger, preferCdp);
      for (let w = 0; w < 8; w++) {
        await delay(180);
        existing = findOpenModelMenuEntries();
        if (existing.length > 0) return existing;
      }
      return [];
    };

    const verifyModelSwitched = async () => {
      for (let chk = 0; chk < 8; chk++) {
        await delay(200);
        // 严禁回落到已脱离 DOM (isConnected=false) 的旧 overlay，否则会读到切模型前的旧文案（如 Omni 1.2 Flash）导致误判失败！
        const curOverlay = getLiveSettingsOverlay();
        const freshBtn = curOverlay ? findModelTriggerButtonInOverlay(curOverlay) : null;
        if (!curOverlay || !freshBtn) {
          // 切换模型有时会关闭整个设置面板，由调用方重新打开后再做最终校验
          return { confirmed: true, panelClosed: true, text: "" };
        }
        const nowText = readModelTriggerText(freshBtn);
        if (isModelNameMatch(nowText, targetDisplayName, targetModelId)) {
          return { confirmed: true, panelClosed: false, text: nowText };
        }
      }
      const curOverlay = getLiveSettingsOverlay();
      const freshBtn = curOverlay ? findModelTriggerButtonInOverlay(curOverlay) : null;
      return { confirmed: false, panelClosed: !curOverlay || !freshBtn, text: readModelTriggerText(freshBtn) };
    };

    // 2. 先尝试常规 DOM 点击，若菜单未弹出或点击未生效则自动升级为 CDP 硬件点击
    let lastMenuLabels = [];
    for (const useCdp of [false, true]) {
      const entries = await openDropdownAndGetEntries(useCdp);
      if (entries.length === 0) {
        console.warn(`[FlowUI] ${useCdp ? "CDP 硬件点击" : "DOM 点击"}未能展开模型下拉菜单`);
        continue;
      }
      lastMenuLabels = entries.map(e => e.text);
      console.log(`[FlowUI] 下拉菜单可用模型 (${entries.length} 个): ${lastMenuLabels.join(" | ")}`);

      const hit = entries.find(e => isModelNameMatch(e.text, targetDisplayName, targetModelId));
      if (!hit) {
        console.warn(`[FlowUI] ❌ 下拉菜单中未找到 "${targetDisplayName}"（当前菜单项: ${lastMenuLabels.join(" / ")}），关闭菜单`);
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, composed: true }));
        await delay(300);
        throw durationError(`Flow 模型下拉菜单中未找到「${targetDisplayName}」（可用模型：${lastMenuLabels.join("、")}），已阻止生成以免误用错误模型`);
      }

      console.log(`[FlowUI] 🎯 ${useCdp ? "[CDP 硬件点击]" : "[DOM 点击]"} 选中目标模型: "${hit.text}"`);
      await clickElementWithCdpFallback(hit.btn, useCdp);
      const v = await verifyModelSwitched();
      if (v.confirmed) {
        await delay(v.panelClosed ? 600 : 400);
        console.log(`[FlowUI] ✅ 模型切换已确认生效: "${v.text || hit.text}"${v.panelClosed ? "（设置面板已收起，将在重开后复核）" : ""}`);
        return true;
      }
      console.warn(`[FlowUI] ⚠️ ${useCdp ? "CDP" : "DOM"} 点击「${hit.text}」后当前模型仍显示为 "${v.text}"，准备降级重试...`);
    }

    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, composed: true }));
    await delay(250);
    const curOverlay = getLiveSettingsOverlay();
    const finalText = curOverlay ? readModelTriggerText(findModelTriggerButtonInOverlay(curOverlay)) : "";
    if (finalText && isModelNameMatch(finalText, targetDisplayName, targetModelId)) {
      return true;
    }
    throw durationError(
      `未能将 Flow 模型切换为「${targetDisplayName}」（当前仍为「${finalText || currentModelText || "未识别"}」` +
      `${lastMenuLabels.length ? "，菜单项：" + lastMenuLabels.join("、") : ""}），已阻止生成以免误用错误模型/误扣积分`
    );
  }

  async function syncPageVideoSettings(settings) {
    const { resolution, aspectRatio, videoModel, footageType, count, duration } = settings;
    const targetCount = count || 1;
    const targetRes = resolution || "VIDEO_RESOLUTION_720P";
    const targetAspect = aspectRatio || "ASPECT_RATIO_9_16";
    const targetFootage = footageType || "VIDEO_FRAMES";

    console.log(`[FlowUI] 开始同步视频设置: 模式=${targetFootage}, 比例=${targetAspect}, 分辨率=${targetRes}, 数量=${targetCount}, 时长=${duration || '默认'}, 模型=${videoModel || '默认'}`);

    // 0-B. 尝试全局 store 兜底设置
    try {
      if (window.promptBoxStore && typeof window.promptBoxStore.setState === "function") {
        window.promptBoxStore.setState({
          videoResolution: targetRes,
          selectedVideoResolution: targetRes,
          resolution: targetRes,
          aspectRatio: targetAspect === "ASPECT_RATIO_9_16" ? "PORTRAIT" : (targetAspect === "ASPECT_RATIO_1_1" ? "SQUARE" : "LANDSCAPE"),
          outputsPerPrompt: targetCount,
          videoModelFamilyId: videoModel || "omni_1_2_flash",
          mode: targetFootage
        });
      }
    } catch (storeErr) {
      console.warn("[FlowUI] promptBoxStore 兜底更新提示:", storeErr);
    }

    const findSettingsTriggerBtn = findFlowSettingsTriggerButton;

    // 1. 定位页面底部的设置按钮 (模型切换后页面可能重新渲染，需要重试)
    let settingsBtn = null;
    for (let retry = 0; retry < 8; retry++) {
      settingsBtn = findSettingsTriggerBtn();
      if (settingsBtn) break;
      console.log(`[FlowUI] 等待设置按钮出现... (${retry + 1}/8)`);
      await delay(500);
    }
    
    if (!settingsBtn) {
      throw durationError("未找到 Flow 设置按钮，无法确认任务秒数");
    }

    // 检查按钮文本摘要是否已经完全符合预期（兼容简中/繁中/英文，如 `x 1` vs `x1`）
    const summaryText = (settingsBtn.textContent || "").toLowerCase();
    const summaryCompact = summaryText.replace(/\s+/g, "");
    const resKey = targetRes.includes("360") ? "360p" : (targetRes.includes("1080") ? "1080p" : "720p");
    const aspectKey = targetAspect.includes("9_16") ? "crop_9_16" : (targetAspect.includes("1_1") ? "crop_1_1" : "crop_16_9");
    const aspectTextKey = targetAspect.includes("9_16") ? "9:16" : (targetAspect.includes("1_1") ? "1:1" : "16:9");
    const countKey = `x${targetCount}`;

    const resMatched = summaryCompact.includes(resKey);
    const aspectMatched = summaryCompact.includes(aspectKey) || summaryCompact.includes(aspectTextKey);
    const countMatched = summaryCompact.includes(countKey);
    const modelMatched = !videoModel || isModelNameMatch(summaryText, MODEL_DISPLAY_NAMES[videoModel] || videoModel, videoModel);
    const footageMatched = targetFootage === "VIDEO_FRAMES"
      ? (/(帧|影格|frame|crop_free)/i.test(summaryText) && !!document.querySelector("flow-ingredient-bar .frame-trigger"))
      : /(素材|原料|ingredient|reference|chrome_extension)/i.test(summaryText);

    // 如果摘要已经完美满足（分辨率、比例、数量、模型、模式全部一致且无强制秒数校验），才跳过设置弹窗
    if (duration == null && resMatched && aspectMatched && countMatched && modelMatched && footageMatched) {
      console.log(`[FlowUI] 当前设置摘要 (${settingsBtn.textContent.trim()}) 已满足要求，无需重复开启设置弹窗`);
      return;
    }

    // 2. 点击设置按钮弹出 CDK Overlay 设置面板 (带重试)
    let overlay = null;
    for (let retry = 0; retry < 3; retry++) {
      console.log(`[FlowUI] 正在点击设置按钮弹出设置面板... (尝试 ${retry + 1}/3)`);
      // 每次重试都重新查找按钮（防止 DOM 被替换）
      const freshBtn = findSettingsTriggerBtn() || settingsBtn;
      freshBtn.click();
      
      // 等待面板出现
      for (let wait = 0; wait < 8; wait++) {
        await delay(400);
        overlay = document.querySelector(".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay");
        if (overlay) break;
      }
      if (overlay) break;
      console.warn(`[FlowUI] 第 ${retry + 1} 次点击后设置面板未出现，重试...`);
      await delay(500);
    }
    
    if (!overlay) {
      throw durationError("未打开 Flow 设置面板，无法设置任务秒数");
    }

    const querySettingsOverlay = () => {
      const candidates = Array.from(document.querySelectorAll(
        ".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay"
      ));
      return candidates.find(el => el && el.isConnected !== false && (typeof fcIsVisible !== "function" || fcIsVisible(el))) || candidates[0] || null;
    };

    const ensureSettingsOverlayOpen = async (reason = "") => {
      let cur = (overlay && overlay.isConnected !== false && (typeof fcIsVisible !== "function" || fcIsVisible(overlay)))
        ? overlay
        : querySettingsOverlay();
      if (cur) {
        overlay = cur;
        return overlay;
      }
      if (reason) console.log(`[FlowUI] 设置面板已关闭 (${reason})，正在自动重新打开...`);
      for (let retry = 0; retry < 3; retry++) {
        const freshBtn = findSettingsTriggerBtn() || settingsBtn;
        if (freshBtn) freshBtn.click();
        for (let wait = 0; wait < 8; wait++) {
          await delay(350);
          cur = querySettingsOverlay();
          if (cur) {
            overlay = cur;
            return overlay;
          }
        }
        await delay(400);
      }
      return null;
    };

    // 3. 通用切换助手：每次查询前自动校验 overlay 是否仍挂载在 DOM 中，防止切换模型/视频类型后误读已脱离的旧节点
    function setToggle(ariaLabels, matcher) {
      if (!overlay || overlay.isConnected === false) {
        const refreshed = querySettingsOverlay();
        if (refreshed) overlay = refreshed;
      }
      if (!overlay) return false;
      const labelList = Array.isArray(ariaLabels) ? ariaLabels : [ariaLabels];
      let toggleGroup = null;
      for (const lbl of labelList) {
        toggleGroup = overlay.querySelector(`flow-toggles[aria-label="${lbl}"]`) ||
                      overlay.querySelector(`flow-toggles[aria-label*="${lbl}" i]`);
        if (toggleGroup) break;
      }

      // 兜底：若 aria-label 因界面语言未知未命中，扫描面板内所有 flow-toggles 寻找包含匹配项的组
      const candidateGroups = toggleGroup
        ? [toggleGroup]
        : Array.from(overlay.querySelectorAll("flow-toggles, mat-button-toggle-group"));

      for (const grp of candidateGroups) {
        const toggles = grp.querySelectorAll("mat-button-toggle");
        for (const t of toggles) {
          const clone = t.cloneNode(true);
          clone.querySelectorAll("mat-icon").forEach(ic => ic.remove());
          const pureText = (clone.textContent || "").trim();
          const fullText = (t.textContent || "").trim();
          const icon = (t.querySelector("mat-icon")?.textContent || "").trim();
          const isChecked = t.classList.contains("mat-button-toggle-checked") ||
                            t.querySelector("button")?.getAttribute("aria-checked") === "true";

          const isMatch = typeof matcher === "function"
            ? (matcher(pureText, icon, t) || matcher(fullText, icon, t))
            : (pureText.includes(matcher) || fullText.includes(matcher) || icon.includes(matcher));
          if (isMatch) {
            if (!isChecked) {
              const btn = t.querySelector("button.mat-button-toggle-button") || t.querySelector("button") || t;
              console.log(`[FlowUI] 切换设置 [${labelList[0]}] -> ${pureText || icon}`);
              btn.click();
              return "switched";
            } else {
              console.log(`[FlowUI] 设置 [${labelList[0]}] 已经是目标状态: ${pureText || icon}`);
              return "already";
            }
          }
        }
      }
      console.warn(`[FlowUI] 设置面板内未找到切换组: [${labelList.join(" / ")}]`);
      return false;
    }

    // 3.1 先确保顶层模式是“视频 / 影片 / Video”，这样模型选择器才会显示视频生成模型
    setToggle(["模式", "Mode"], (text, icon) => /(视频|影片|video)/i.test(text) || icon === "videocam");
    await delay(150);

    // 3.2 在设置面板内部自动切换模型 (模型选择器在面板里)
    if (videoModel) {
      const modelSwitched = await switchModelInPanel(overlay, videoModel);
      if (modelSwitched) {
        // 模型切换后设置面板可能已经关闭或重新渲染，需要重新打开并在新面板上二次确认目标模型已生效
        console.log("[FlowUI] 模型已切换，检查设置面板是否需要重新打开...");
        const liveOverlay = await ensureSettingsOverlayOpen("模型切换后");
        if (!liveOverlay) {
          throw durationError("模型切换后无法重新打开设置面板");
        }
        const postBtn = findModelTriggerButtonInOverlay(liveOverlay);
        const postTxt = readModelTriggerText(postBtn);
        const wantName = MODEL_DISPLAY_NAMES[videoModel] || videoModel;
        if (postTxt && !isModelNameMatch(postTxt, wantName, videoModel)) {
          console.warn(`[FlowUI] ⚠️ 重开设置面板后检测到模型仍为 "${postTxt}"，执行二次切换 -> "${wantName}"`);
          await switchModelInPanel(liveOverlay, videoModel);
          const liveOverlay2 = await ensureSettingsOverlayOpen("二次切换模型后");
          if (!liveOverlay2) {
            throw durationError("二次切换模型后无法重新打开设置面板");
          }
        }
        console.log("[FlowUI] 设置面板已就绪，继续配置其他参数...");
      }
    }

    // (a) 模式: 再次确认切换为“视频 / 影片 / Video”
    await ensureSettingsOverlayOpen("设置模式前");
    setToggle(["模式", "Mode"], (text, icon) => /(视频|影片|video)/i.test(text) || icon === "videocam");
    await delay(150);

    // (b) 视频类型: 切换为“帧 / 影格 / Frames”或“素材 / Ingredients”
    await ensureSettingsOverlayOpen("设置视频类型前");
    let footageSwitchRes = false;
    if (targetFootage === "VIDEO_FRAMES") {
      footageSwitchRes = setToggle(["视频类型", "影片類型", "Video type", "Type"], (text, icon) => /(帧|影格|frame)/i.test(text) || icon === "crop_free");
    } else {
      footageSwitchRes = setToggle(["视频类型", "影片類型", "Video type", "Type"], (text, icon) => /(素材|原料|ingredient|reference)/i.test(text) || icon === "chrome_extension");
    }
    await delay(footageSwitchRes === "switched" ? 300 : 150);

    // (c) 宽高比 / 顯示比例 / Aspect ratio: 切换为“9:16”或“16:9”
    await ensureSettingsOverlayOpen("设置宽高比前");
    if (targetAspect.includes("9_16")) {
      setToggle(["宽高比", "顯示比例", "長寬比", "Aspect ratio"], (text, icon) => text.includes("9:16") || icon === "crop_9_16");
    } else if (targetAspect.includes("1_1")) {
      setToggle(["宽高比", "顯示比例", "長寬比", "Aspect ratio"], (text, icon) => text.includes("1:1") || icon === "crop_1_1");
    } else {
      setToggle(["宽高比", "顯示比例", "長寬比", "Aspect ratio"], (text, icon) => text.includes("16:9") || icon === "crop_16_9");
    }
    await delay(150);

    // 3.0 专属分辨率切换与校验助手：精准定位 <flow-toggles aria-label="视频分辨率">，
    // 优先读取 .toggle-text（自动忽略 360p 按钮内附带的 <mat-icon>info</mat-icon>），点击后校验 aria-checked="true" / .mat-button-toggle-checked。
    const findResolutionToggleGroup = (rootOverlay) => {
      if (!rootOverlay) return null;
      const ariaLabels = ["视频分辨率", "影片解析度", "解析度", "分辨率", "Video resolution", "Output resolution", "Resolution"];
      for (const lbl of ariaLabels) {
        const hit = rootOverlay.querySelector(`flow-toggles[aria-label="${lbl}"]`) ||
                    rootOverlay.querySelector(`flow-toggles[aria-label*="${lbl}" i]`);
        if (hit && hit.querySelector("mat-button-toggle")) return hit;
      }
      const allGroups = Array.from(rootOverlay.querySelectorAll("flow-toggles, mat-button-toggle-group"));
      for (const grp of allGroups) {
        const toggles = Array.from(grp.querySelectorAll("mat-button-toggle"));
        if (toggles.length < 2) continue;
        const labels = toggles.map(t => {
          const tt = t.querySelector(".toggle-text");
          if (tt) return (tt.textContent || "").trim().toLowerCase();
          const c = t.cloneNode(true);
          c.querySelectorAll("mat-icon").forEach(ic => ic.remove());
          return (c.textContent || "").trim().toLowerCase();
        });
        if (labels.some(l => /\b360p\b/.test(l)) && labels.some(l => /\b720p\b/.test(l))) {
          return grp;
        }
      }
      return null;
    };

    const readTogglePureLabel = (toggleEl) => {
      const tt = toggleEl.querySelector(".toggle-text");
      if (tt) return (tt.textContent || "").trim().toLowerCase();
      const c = toggleEl.cloneNode(true);
      c.querySelectorAll("mat-icon").forEach(ic => ic.remove());
      return (c.textContent || "").trim().toLowerCase();
    };

    const isToggleOptionChecked = (toggleEl) => {
      if (!toggleEl) return false;
      const btn = toggleEl.querySelector("button.mat-button-toggle-button") || toggleEl.querySelector("button");
      return (
        toggleEl.classList.contains("mat-button-toggle-checked") ||
        btn?.getAttribute("aria-checked") === "true" ||
        btn?.getAttribute("aria-pressed") === "true"
      );
    };

    const ensureResolutionInPanel = async (wantResKey, phaseLabel = "设置分辨率") => {
      const curOverlay = await ensureSettingsOverlayOpen(phaseLabel);
      if (!curOverlay) return "no_overlay";
      let grp = findResolutionToggleGroup(curOverlay);
      if (!grp) {
        console.log(`[FlowUI] 当前模型设置面板未显示「视频分辨率」选项（${phaseLabel}），跳过分辨率切换`);
        return "unavailable";
      }

      const findTargetToggle = (groupEl) => {
        const toggles = Array.from(groupEl.querySelectorAll("mat-button-toggle"));
        const wantLow = String(wantResKey || "720p").toLowerCase();
        return toggles.find(t => readTogglePureLabel(t) === wantLow) ||
               toggles.find(t => readTogglePureLabel(t).includes(wantLow)) ||
               null;
      };

      let targetToggle = findTargetToggle(grp);
      if (!targetToggle) {
        console.warn(`[FlowUI] 分辨率切换组内未找到目标档位 ${wantResKey}`);
        return "not_found";
      }
      if (isToggleOptionChecked(targetToggle)) {
        console.log(`[FlowUI] ✅ 视频分辨率已是目标状态: ${wantResKey} (${phaseLabel})`);
        return "already";
      }

      for (let attempt = 1; attempt <= 3; attempt++) {
        const liveOv = querySettingsOverlay() || curOverlay;
        grp = findResolutionToggleGroup(liveOv);
        targetToggle = grp ? findTargetToggle(grp) : null;
        if (!targetToggle) break;
        if (isToggleOptionChecked(targetToggle)) {
          console.log(`[FlowUI] ✅ 已确认视频分辨率 -> ${wantResKey} (${phaseLabel})`);
          return "switched";
        }
        const btn = targetToggle.querySelector("button.mat-button-toggle-button") || targetToggle.querySelector("button") || targetToggle;
        console.log(`[FlowUI] 切换设置 [视频分辨率] -> ${wantResKey} (${phaseLabel}, 尝试 ${attempt}/3)`);
        try {
          if (attempt === 1) {
            btn.click();
          } else {
            const clickTarget = targetToggle.querySelector(".toggle-text") || btn;
            const rect = clickTarget.getBoundingClientRect ? clickTarget.getBoundingClientRect() : { left: 0, top: 0, width: 10, height: 10 };
            const cx = rect.left + Math.max(2, rect.width / 2);
            const cy = rect.top + Math.max(2, rect.height / 2);
            const opts = { bubbles: true, cancelable: true, composed: true, clientX: cx, clientY: cy, button: 0, buttons: 1 };
            try { clickTarget.dispatchEvent(new PointerEvent("pointerdown", opts)); } catch (_) {}
            try { clickTarget.dispatchEvent(new MouseEvent("mousedown", opts)); } catch (_) {}
            try { clickTarget.dispatchEvent(new PointerEvent("pointerup", { ...opts, buttons: 0 })); } catch (_) {}
            try { clickTarget.dispatchEvent(new MouseEvent("mouseup", { ...opts, buttons: 0 })); } catch (_) {}
            btn.click();
          }
        } catch (clickErr) {
          console.warn(`[FlowUI] 点击分辨率按钮 ${wantResKey} 异常:`, clickErr);
        }
        await delay(180);

        const postOv = querySettingsOverlay() || curOverlay;
        const postGrp = findResolutionToggleGroup(postOv);
        const postToggle = postGrp ? findTargetToggle(postGrp) : null;
        if (postToggle && isToggleOptionChecked(postToggle)) {
          console.log(`[FlowUI] ✅ 已切换并确认视频分辨率 -> ${wantResKey} (${phaseLabel})`);
          return "switched";
        }
      }
      console.warn(`[FlowUI] ⚠️ 分辨率按钮 ${wantResKey} 点击后未检测到选中态，继续后续步骤`);
      return "unverified";
    };

    // (d) 视频分辨率 / 影片解析度 / Video resolution: 精准切换并校验 360p / 720p (Veo 3.1 Lite 无此项时自动跳过)
    await ensureResolutionInPanel(resKey, "设置分辨率前");
    await delay(150);

    // (e) 输出数量 / 生成數量 / Outputs: 强制切换为目标数量 (兼容 `x1` 与 `x 1`)
    await ensureSettingsOverlayOpen("设置输出数量前");
    setToggle(["输出数量", "生成數量", "輸出數量", "Outputs", "Count"], (text) => text.replace(/\s+/g, "").toLowerCase() === `x${targetCount}`);
    await delay(150);

    // (f) 确保设置面板仍处于展开状态后再选择时长（Veo 3.1 Lite / Lower Priority 切视频类型后可能收起面板）
    const overlayForDur = await ensureSettingsOverlayOpen("设置视频时长前");
    if (!overlayForDur) {
      throw durationError(`设置时长前无法打开 Flow 设置面板，无法确认 ${duration || "目标"} 秒`);
    }
    try {
      await applyDurationSetting(duration, videoModel);
    } catch (err) {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
      throw err;
    }

    // (g) 时长调整完成后二次复核视频分辨率（防止切换时长导致 Flow 面板把 360p 重置回 720p）
    await ensureResolutionInPanel(resKey, "时长后复核分辨率");

    // 4. 关闭设置面板（先记录最新计费信息，再使用 Escape + backdrop + 最新设置触发按钮关闭，绝不误点已失效的旧 settingsBtn 或反手重开）
    try {
      const ovBeforeClose = querySettingsOverlay();
      if (ovBeforeClose) {
        const liveCost = readFlowCreditCostFromOverlay(ovBeforeClose);
        if (liveCost !== null) {
          lastObservedFlowPanelInfo = {
            ...lastObservedFlowPanelInfo,
            modelText: readModelTriggerText(findModelTriggerButtonInOverlay(ovBeforeClose)) || lastObservedFlowPanelInfo.modelText,
            creditCost: liveCost,
            ts: Date.now(),
          };
        }
      }
    } catch (_) {}
    console.log("[FlowUI] 完成设置配置，关闭设置弹窗...");
    try {
      const escEv = new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true, composed: true });
      (document.activeElement && document.activeElement !== document.body ? document.activeElement : document.body)?.dispatchEvent?.(escEv);
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true, composed: true }));
      await delay(220);
      if (querySettingsOverlay()) {
        const backdrops = Array.from(document.querySelectorAll(".cdk-overlay-backdrop"));
        if (backdrops.length > 0) {
          backdrops.forEach(bd => { try { bd.click(); } catch (_) {} });
          await delay(220);
        }
      }
      if (querySettingsOverlay()) {
        const freshCloseBtn = findSettingsTriggerBtn();
        if (freshCloseBtn && freshCloseBtn.isConnected !== false) {
          freshCloseBtn.click();
          await delay(200);
        }
      }
    } catch (e) {}

    await delay(300);
  }

  // 模拟真实的用户单击操作（仅执行一次完整的 down/up/click 流程，杜绝重复连击）
  function simulateClick(el) {
    if (!el) return;
    try { if (typeof el.focus === "function") el.focus(); } catch (_) {}
    try {
      if (typeof PointerEvent !== "undefined") {
        el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, view: window }));
        el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, view: window }));
      }
    } catch (_) {}
    // 关键：严格只触发一次真实的 click，避免多次提交！
    if (typeof el.click === "function") {
      el.click();
    } else {
      el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }));
    }
  }

  // 安全派发鼠标/指针事件（避免 click 事件被二次重复触发）
  function safeDispatchMouse(el, type) {
    if (!el) return;
    if (type === "click") {
      simulateClick(el);
      return;
    }
    try {
      if (typeof PointerEvent !== "undefined" && type.startsWith("pointer")) {
        el.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, view: window }));
      } else if (typeof MouseEvent !== "undefined") {
        el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: window }));
      }
    } catch (_) {}
  }

  // ----------------------------------------------------
  // 素材选择弹窗（「选择画面图像」/ Choose frame image）精确选图
  //   问题：Flow 中上传的素材很多时，目标图片不在弹窗可视区域（虚拟滚动 / 懒加载），旧逻辑只在已渲染的
  //        卡片里做模糊匹配，会选不到或选错（例如整个列表容器的文本 "1.jpg4.jpg2.jpg…" 被当成命中）。
  //   方案：① 在「搜索资源 / Search assets」框中输入目标文件名过滤，只接受「文件名完全一致」的行；
  //        ② 没有搜索框或搜索无结果时，逐屏滚动列表查找完全一致的行；
  //        ③ 同名多张时取列表中第一条（弹窗默认按「最近」排序，即最新上传的那张）；
  //        ④ 等缩略图加载 → 点击 → 确认已选中 → 点击「添加到提示 / Add to prompt」。
  // ----------------------------------------------------

  // <fc-asset-name-match> 纯函数（tests/test_asset_name_match.js 会抽取此段做单元测试，请勿删除标记）
  const FC_ASSET_IMG_EXT_RE = /\.(jpe?g|png|webp|gif|bmp|heic|heif|avif)$/i;

  // 文件名归一化：全角转半角 (NFKC)、去零宽字符、合并空白、转小写
  function normalizeAssetName(name) {
    if (name === null || name === undefined) return "";
    let s = String(name);
    try { s = s.normalize("NFKC"); } catch (_) {}
    return s
      .replace(/[\u200B-\u200F\u2060\uFEFF]/g, "")
      .replace(/\s+/g, " ")
      .trim()
      .toLowerCase();
  }

  function splitAssetExt(normName) {
    const m = normName.match(FC_ASSET_IMG_EXT_RE);
    if (!m) return { stem: normName, ext: "" };
    let ext = m[1].toLowerCase();
    if (ext === "jpeg") ext = "jpg";
    if (ext === "heif") ext = "heic";
    return { stem: normName.slice(0, normName.length - m[0].length).trim(), ext };
  }

  // 文件名「完全一致」判定（严禁子串匹配："1.jpg" 绝不会匹配 "21.jpg" / "11.jpg" / "FC0001.jpg"）
  function isExactAssetNameMatch(targetName, pageName) {
    const t = normalizeAssetName(targetName);
    const p = normalizeAssetName(pageName);
    if (!t || !p) return false;
    if (t === p) return true;
    const a = splitAssetExt(t), b = splitAssetExt(p);
    if (!a.stem || a.stem !== b.stem) return false;
    if (a.ext && b.ext) return a.ext === b.ext; // 仅 jpg ≡ jpeg 视为相同
    // 某一方未显示扩展名：只有主文件名足够独特（≥4 字符且不是纯数字，如 FC0001）才认可，
    // 防止弹窗里的计数文字 "1" 误命中 "1.jpg"
    return a.stem.length >= 4 && !/^\d+$/.test(a.stem);
  }

  // 是否像一个图片文件名（用于判断弹窗是否显示了文件名）
  function looksLikeAssetFileName(text) {
    const n = normalizeAssetName(text);
    return !!n && n.length <= 160 && FC_ASSET_IMG_EXT_RE.test(n);
  }

  // 搜索关键词：先用完整文件名，再退回不含扩展名的主文件名（部分搜索实现不索引扩展名）
  function buildAssetSearchQueries(targetName) {
    const raw = String(targetName || "").trim();
    if (!raw) return [];
    const stem = raw.replace(FC_ASSET_IMG_EXT_RE, "").trim();
    return [...new Set([raw, stem].filter(Boolean))];
  }

  // 从候选列表（已按列表顺序排列）中挑出第一条完全一致的项；同名多张时即「最近」排序下最新的一张
  function pickExactAssetCandidate(candidates, targetName) {
    for (const c of candidates || []) {
      if (!c) continue;
      const names = Array.isArray(c.names) ? c.names : [c.name];
      if (names.some(n => isExactAssetNameMatch(targetName, n))) return c;
    }
    return null;
  }
  // </fc-asset-name-match>

  function fcIsVisible(el) {
    if (!el || !el.isConnected || typeof el.getBoundingClientRect !== "function") return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== "hidden" && cs.display !== "none";
  }

  // 轮询等待：fn 返回真值即结束并返回该值；超时返回 null
  async function fcWaitFor(fn, timeoutMs = 3000, intervalMs = 200) {
    const start = Date.now();
    while (true) {
      let v = null;
      try { v = fn(); } catch (_) { v = null; }
      if (v) return v;
      if (isStopRequested || Date.now() - start >= timeoutMs) return null;
      await delay(intervalMs);
    }
  }

  // React / Angular 兼容地写入输入框：走原生 value setter 再派发 input/change 事件
  function setNativeInputValue(input, value) {
    if (!input) return;
    const v = String(value ?? "");
    try { input.focus(); } catch (_) {}
    try {
      const proto = (typeof HTMLTextAreaElement !== "undefined" && input instanceof HTMLTextAreaElement)
        ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) setter.call(input, v); else input.value = v;
    } catch (_) {
      input.value = v;
    }
    try {
      input.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: false, inputType: v ? "insertText" : "deleteContentBackward", data: v || null }));
    } catch (_) {
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
    input.dispatchEvent(new Event("change", { bubbles: true }));
    try { input.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, key: v ? v.slice(-1) : "Backspace" })); } catch (_) {}
  }

  // 弹窗中的「搜索资源 / Search assets」输入框
  function findAssetSearchInput(root) {
    if (!root || typeof root.querySelectorAll !== "function") return null;
    const inputs = Array.from(root.querySelectorAll("input, textarea")).filter(i => {
      const type = String(i.getAttribute("type") || "text").toLowerCase();
      return (type === "text" || type === "search") && !i.disabled && !i.readOnly && fcIsVisible(i);
    });
    const re = /(搜索|搜尋|检索|檢索|查找|search|find|filter)/i;
    const hint = i => [
      i.getAttribute("placeholder"), i.getAttribute("aria-label"), i.getAttribute("title"),
      i.getAttribute("type") === "search" ? "search" : "",
      i.getAttribute("role") === "searchbox" ? "search" : "",
      i.closest("[role='search']") ? "search" : ""
    ].join(" ");
    return inputs.find(i => re.test(hint(i))) || null;
  }

  function fcButtonLabel(b) {
    return ((b.textContent || "") + " " + (b.getAttribute("aria-label") || "") + " " + (b.getAttribute("title") || "")).replace(/\s+/g, " ").trim();
  }

  function fcIsButtonEnabled(b) {
    return !!b && !b.disabled && !b.hasAttribute("disabled") && b.getAttribute("aria-disabled") !== "true" &&
      !b.classList.contains("mat-mdc-button-disabled") && !b.classList.contains("flow-button-disabled");
  }

  // 「添加到提示 / Add to prompt」按钮（strictOnly=true 时只认明确文案）
  function findAddToPromptButton(root, strictOnly = false) {
    if (!root || typeof root.querySelectorAll !== "function") return null;
    const btns = Array.from(root.querySelectorAll("button, [role='button']")).filter(fcIsVisible);
    const strong = /(添加到提示|新增到提示|加入提示|添加至提示|新增至提示|加到提示|新增至提示詞|加入提示詞|add to prompt|insert into prompt|add to the prompt)/i;
    const hit = btns.filter(b => strong.test(fcButtonLabel(b)));
    if (hit.length) return hit[hit.length - 1];
    if (strictOnly) return null;
    const cancel = /(取消|关闭|關閉|返回|上传|上傳|cancel|close|dismiss|back|upload)/i;
    const weak = /(添加|新增|加入|插入|使用|选择|選擇|選取|确认|確認|确定|確定|完成|add|insert|use|select|confirm|done|apply)/i;
    const weakHits = btns.filter(b => {
      const t = fcButtonLabel(b);
      return t && t.length <= 40 && !cancel.test(t) && weak.test(t) && !b.querySelector("img") && !looksLikeAssetFileName(t);
    });
    return weakHits.length ? weakHits[weakHits.length - 1] : null;
  }

  // 定位素材选择弹窗：优先含搜索框 / 侧栏分类 / 图片 / 「添加到提示」按钮的最上层弹窗
  function findAssetPickerDialog(hintPanel) {
    const cands = Array.from(document.querySelectorAll("mat-dialog-container, [role='dialog'], .cdk-overlay-pane, .add-menu-popover-container, .flow-menu-panel"))
      .filter(p => fcIsVisible(p) && !p.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog"));
    if (hintPanel && fcIsVisible(hintPanel) && !cands.includes(hintPanel)) cands.push(hintPanel);
    let best = null, bestScore = 0;
    cands.forEach((p, i) => {
      let score = 0;
      if (findAssetSearchInput(p)) score += 4;
      if (p.querySelector("flow-add-menu-side-nav, flow-add-menu-asset-list")) score += 3;
      if (p.querySelector("img")) score += 2;
      if (findAddToPromptButton(p, true)) score += 3;
      const heading = p.querySelector("h1, h2, h3, [role='heading'], .mat-mdc-dialog-title, [mat-dialog-title]");
      if (heading && /(选择画面|選擇畫面|画面图像|畫面圖像|选择图片|選擇圖片|choose.*(frame|image)|select.*(frame|image)|frame image)/i.test(heading.textContent || "")) score += 2;
      score += i * 0.001; // 同分时取 DOM 中更靠后的（更上层 / 更内层）弹窗
      if (score > bestScore) { best = p; bestScore = score; }
    });
    return bestScore >= 2 ? best : null;
  }

  // 收集容器内所有「可能承载文件名」的元素：自身直接文本 / 短的完整文本 / aria-label / title / alt
  function collectAssetNameEntries(root) {
    const out = [];
    if (!root || typeof root.querySelectorAll !== "function") return out;
    const skipTags = new Set(["INPUT", "TEXTAREA", "SCRIPT", "STYLE", "MAT-ICON", "SVG", "PATH"]);
    for (const el of root.querySelectorAll("*")) {
      if (skipTags.has(String(el.tagName).toUpperCase())) continue;
      const cls = typeof el.className === "string" ? el.className : "";
      if (/(google-symbols|material-icons|material-symbols)/.test(cls)) continue;
      const names = [];
      let own = "";
      for (const n of el.childNodes) if (n.nodeType === 3) own += n.nodeValue;
      own = own.trim();
      if (own) names.push(own);
      if (el.children && el.children.length) {
        const full = (el.textContent || "").replace(/\s+/g, " ").trim();
        if (full && full.length <= 160 && full !== own) names.push(full);
      }
      for (const a of ["aria-label", "title", "alt", "data-name", "data-file-name", "data-filename"]) {
        const v = el.getAttribute && el.getAttribute(a);
        if (v && v.trim()) names.push(v.trim());
      }
      if (names.length) out.push({ el, names });
    }
    return out;
  }

  // 从「文件名元素」向上找到可点击的列表行（不能是整个弹窗 / 预览区 / 含搜索框的大容器）
  function resolveAssetRow(el, dialog) {
    if (!el || !dialog) return null;
    const dRect = dialog.getBoundingClientRect();
    const dArea = Math.max(1, dRect.width * dRect.height);
    const searchInput = findAssetSearchInput(dialog);
    const okRow = (n) => {
      if (!n || n === dialog || !dialog.contains(n)) return false;
      if (searchInput && n.contains(searchInput)) return false;
      if (findAddToPromptButton(n, true)) return false; // 含「添加到提示」按钮的是预览区 / 整体容器
      const r = n.getBoundingClientRect();
      return r.width * r.height <= dArea * 0.6;
    };
    const ROW_SEL = "[role='option'], [role='listitem'], [role='row'], [role='gridcell'], [role='menuitem'], [role='radio'], " +
      "[role='checkbox'], [role='button'], button, li, a[href], flow-grid-tile-container, [data-tile-id], [data-media-id], [tabindex]";
    for (let cur = el; cur && cur !== dialog; cur = cur.parentElement) {
      if (typeof cur.matches === "function" && cur.matches(ROW_SEL) && okRow(cur)) return cur;
    }
    // 无语义标记时：向上找到「与兄弟节点同结构、且含缩略图 / 加载圈」的那一层
    for (let cur = el; cur && cur.parentElement && cur.parentElement !== dialog && dialog.contains(cur.parentElement); cur = cur.parentElement) {
      const parent = cur.parentElement;
      const sameSibs = Array.from(parent.children).filter(c => c.tagName === cur.tagName).length;
      if (sameSibs >= 2 && okRow(cur) &&
          cur.querySelector("img, [role='progressbar'], mat-progress-spinner, mat-spinner, [style*='background-image']")) {
        return cur;
      }
    }
    return okRow(el) ? el : null;
  }

  // 扫描弹窗：返回完全匹配目标文件名的行（按列表视觉顺序），以及弹窗中「像文件名」的元素数量
  function findExactAssetRows(dialog, targetName, imgKey) {
    const entries = collectAssetNameEntries(dialog);
    const rows = [];
    const seen = new Set();
    const sampleNames = [];
    let nameLike = 0;
    const matched = [];
    for (const e of entries) {
      const fileNames = e.names.filter(looksLikeAssetFileName);
      if (fileNames.length) {
        nameLike++;
        if (sampleNames.length < 12 && !sampleNames.includes(fileNames[0])) sampleNames.push(fileNames[0]);
      }
      if (pickExactAssetCandidate([e], targetName)) matched.push(e);
    }
    // 只保留最内层的命中元素（列表只剩一行时，外层容器的完整文本也会等于文件名，不能把容器当成行）
    const deepest = matched.filter(e => !matched.some(o => o !== e && e.el.contains(o.el)));
    for (const e of deepest) {
      const row = resolveAssetRow(e.el, dialog);
      if (!row || seen.has(row)) continue;
      if (rows.some(r => r !== row && row.contains(r))) continue; // 已有更内层的行
      for (let k = rows.length - 1; k >= 0; k--) {
        if (rows[k] !== row && rows[k].contains(row)) { seen.delete(rows[k]); rows.splice(k, 1); }
      }
      seen.add(row);
      rows.push(row);
    }
    // 媒体 ID 全等（部分版本行上带 data-media-id / data-tile-id）
    if (imgKey && !rows.length) {
      dialog.querySelectorAll("[data-media-id], [data-tile-id]").forEach(n => {
        const id = n.getAttribute("data-media-id") || n.getAttribute("data-tile-id") || "";
        if (id && id === imgKey) {
          const row = resolveAssetRow(n, dialog) || n;
          if (!seen.has(row)) { seen.add(row); rows.push(row); }
        }
      });
    }
    // 带缩略图（或加载圈）的列表行优先于只显示文字的元素（如预览区标题）；
    // 当同项目存在多张同名图片（例如今日新传 FC0033.jpg 与旧项目遗留 FC0033.jpg）时，优先选中匹配本次新图 imgKey 的行，其余按最新上传的视觉顺序（从上到下、从左到右）
    const hasThumb = r => !!r.querySelector("img, [role='progressbar'], mat-progress-spinner, mat-spinner, [style*='background-image']");
    const matchesRowKey = r => {
      if (!imgKey || !r) return false;
      const ownId = r.getAttribute?.("data-media-id") || r.getAttribute?.("data-tile-id") || "";
      if (ownId && (ownId === imgKey || ownId.includes(imgKey))) return true;
      const subIdEl = r.querySelector?.("[data-media-id], [data-tile-id]");
      const subId = subIdEl ? (subIdEl.getAttribute("data-media-id") || subIdEl.getAttribute("data-tile-id") || "") : "";
      if (subId && (subId === imgKey || subId.includes(imgKey))) return true;
      return Array.from(r.querySelectorAll?.("img") || []).some(im => String(im.src || "").includes(imgKey));
    };
    rows.sort((a, b) => {
      const ta = hasThumb(a), tb = hasThumb(b);
      if (ta !== tb) return ta ? -1 : 1;
      if (imgKey) {
        const ka = matchesRowKey(a), kb = matchesRowKey(b);
        if (ka !== kb) return ka ? -1 : 1;
      }
      const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
      if (Math.abs(ra.top - rb.top) > 4) return ra.top - rb.top;
      return ra.left - rb.left;
    });
    return { rows, nameLike, sampleNames };
  }

  function findAssetScrollContainer(dialog, sampleEl) {
    const isScrollable = n => {
      if (!n || n.nodeType !== 1) return false;
      if (n.scrollHeight <= n.clientHeight + 4) return false;
      if (String(n.tagName).toUpperCase() === "CDK-VIRTUAL-SCROLL-VIEWPORT") return true;
      return /(auto|scroll|overlay)/.test(getComputedStyle(n).overflowY || "");
    };
    for (let cur = sampleEl; cur && cur !== document.body; cur = cur.parentElement) {
      if (isScrollable(cur)) return cur;
      if (cur === dialog) break;
    }
    let best = null, bestScore = 0;
    dialog.querySelectorAll("*").forEach(n => {
      if (!isScrollable(n)) return;
      const score = n.querySelectorAll("img, [role='progressbar'], mat-progress-spinner").length + 1;
      if (score > bestScore) { best = n; bestScore = score; }
    });
    return best;
  }

  // 逐屏滚动列表查找目标行（兼容虚拟滚动 / 懒加载），到底且不再增长即结束
  async function scrollAssetListForTarget(dialog, scan, maxSteps = 160) {
    let s = scan();
    if (s.rows.length) return s.rows[0];
    const sample = collectAssetNameEntries(dialog).find(e => e.names.some(looksLikeAssetFileName))?.el || dialog.querySelector("img");
    const sc = findAssetScrollContainer(dialog, sample);
    if (!sc) return null;
    try { sc.scrollTop = 0; sc.dispatchEvent(new Event("scroll", { bubbles: true })); } catch (_) {}
    await delay(350);
    let stall = 0;
    for (let i = 0; i < maxSteps; i++) {
      if (isStopRequested) return null;
      s = scan();
      if (s.rows.length) return s.rows[0];
      const atEnd = sc.scrollTop + sc.clientHeight >= sc.scrollHeight - 2;
      if (atEnd) {
        const h = sc.scrollHeight;
        await delay(700); // 等待懒加载追加下一页
        if (sc.scrollHeight <= h + 1) {
          if (++stall >= 2) { s = scan(); return s.rows[0] || null; }
        } else {
          stall = 0;
        }
        continue;
      }
      sc.scrollTop = Math.min(sc.scrollHeight, sc.scrollTop + Math.max(40, Math.round(sc.clientHeight * 0.8)));
      try { sc.dispatchEvent(new Event("scroll", { bubbles: true })); } catch (_) {}
      await delay(350);
    }
    return null;
  }

  function isAssetRowThumbReady(row) {
    if (!row) return false;
    if (row.querySelector("mat-progress-spinner, mat-spinner, [role='progressbar'], .mat-mdc-progress-spinner")) return false;
    const imgs = Array.from(row.querySelectorAll("img"));
    if (!imgs.length) return true; // 背景图或纯文字行
    return imgs.some(i => i.complete && i.naturalWidth > 0);
  }

  function countAttachedReferenceChips() {
    const bar = document.querySelector("flow-ingredient-bar.prompt-ingredient-bar, .prompt-ingredient-bar, flow-ingredient-bar");
    if (bar) {
      const chips = bar.querySelectorAll(
        "flow-ingredient-chip.reference-ingredient-chip, flow-ingredient-chip:not(.frame-trigger), flow-voice-ingredient-chip, .voice-chip, .ingredient-chip"
      );
      if (chips.length > 0) return chips.length;
      const imgChips = bar.querySelectorAll("flow-image-ingredient-chip, img.chip-image").length;
      if (imgChips > 0) return imgChips;
    }
    const edChips = document.querySelectorAll(
      "flow-rich-text-editor [data-chip-type], flow-rich-text-editor .ingredient-chip, flow-rich-text-editor flow-ingredient-chip, flow-rich-text-editor flow-voice-ingredient-chip"
    );
    return edChips.length;
  }

  function isAssetRowSelected(row) {
    const check = n => {
      if (!n || typeof n.getAttribute !== "function") return false;
      if (n.getAttribute("aria-selected") === "true" || n.getAttribute("aria-checked") === "true" || n.getAttribute("aria-pressed") === "true") return true;
      const cur = n.getAttribute("aria-current");
      if (cur && cur !== "false") return true;
      const cls = typeof n.className === "string" ? n.className : "";
      return /(^|[\s_-])(selected|is-selected|checked|asset-item-active|mdc-list-item--selected|mat-mdc-list-item-selected)($|[\s_-])/i.test(cls);
    };
    return check(row) || !!Array.from(row.querySelectorAll("[aria-selected='true'], [aria-checked='true'], [aria-pressed='true']")).length;
  }

  // 统计目标文件名在「该行以外」出现的次数（选中后右侧预览区通常会显示文件名）
  function countExactNameOutsideRow(dialog, row, targetName) {
    return collectAssetNameEntries(dialog).filter(e => !row.contains(e.el) && pickExactAssetCandidate([e], targetName)).length;
  }

  /**
   * 在素材选择弹窗中按「完全一致的文件名」选中图片并点击「添加到提示」。
   * @returns {Promise<{status:string, detail?:string, confirmed?:boolean, dialogOpen?:boolean, sampleNames?:string[]}>}
   *   status: selected | not_found | unrecognized | no_dialog | no_add_button
   */
  async function selectAssetInPickerDialog(panelHint, targetName, { imgKey = "", slotLabel = "首帧", keepDialogOpen = false } = {}) {
    const tag = `[FlowUI][精确选图·${slotLabel}]`;
    const dialog = findAssetPickerDialog(panelHint);
    if (!dialog) return { status: "no_dialog", detail: "未检测到素材选择弹窗" };
    // 若侧栏停留在「语音」分类（例如上一条任务添加了语音），切回「全部」或「图片」以便搜图
    const curVoiceTab = findAddMenuCategoryTab(dialog, "voice");
    if (curVoiceTab && isAddMenuTabSelected(curVoiceTab)) {
      const switchedBack = await ensureAddMenuCategoryTab(dialog, "all") || await ensureAddMenuCategoryTab(dialog, "image");
      if (switchedBack) await delay(250);
    }
    const searchInput = findAssetSearchInput(dialog);
    let sawNames = false;
    let sampleNames = [];
    const scan = () => {
      const s = findExactAssetRows(dialog, targetName, imgKey);
      if (s.nameLike > 0) { sawNames = true; if (s.sampleNames.length) sampleNames = s.sampleNames; }
      return s;
    };

    // 等待列表初次渲染（缩略图可能仍在转圈，但文件名通常先出现）
    await fcWaitFor(() => { const s = scan(); return (s.nameLike > 0 || s.rows.length) ? s : null; }, 4000, 200);

    let found = null;
    let usedSearch = false;
    // ① 搜索框过滤
    if (searchInput) {
      for (const q of buildAssetSearchQueries(targetName)) {
        if (isStopRequested) break;
        usedSearch = true;
        console.log(`${tag} 在「搜索资源」输入: "${q}"`);
        setNativeInputValue(searchInput, q);
        await delay(400);
        const hit = await fcWaitFor(() => { const s = scan(); return s.rows.length ? s : null; }, 6000, 250);
        if (hit) {
          await delay(300); // 过滤结果可能还在重绘，稍等后重新扫描拿最新 DOM 引用
          const again = scan();
          found = (again.rows.length ? again.rows : hit.rows)[0];
          break;
        }
        // 过滤后的结果仍较多（如搜 "1" 命中 1/11/21…）时，目标可能不在可视区：滚动过滤后的列表
        found = await scrollAssetListForTarget(dialog, scan);
        if (found) break;
      }
    }
    // ② 无搜索框或搜索无果：清空搜索，逐屏滚动整个列表
    if (!found) {
      if (usedSearch && searchInput && searchInput.isConnected) {
        setNativeInputValue(searchInput, "");
        await delay(700);
      }
      found = await scrollAssetListForTarget(dialog, scan);
    }
    if (!found) {
      const status = sawNames ? "not_found" : "unrecognized";
      console.warn(`${tag} 未找到文件名完全一致的素材 "${targetName}" (status=${status})，弹窗中的文件名示例:`, sampleNames);
      return { status, detail: sampleNames.length ? `弹窗中可见的文件名示例：${sampleNames.slice(0, 8).join("、")}` : "", sampleNames };
    }

    // ③ 等缩略图加载 → 点击 → 确认选中
    try { found.scrollIntoView({ block: "center", inline: "nearest" }); } catch (_) {}
    await fcWaitFor(() => !found.isConnected || isAssetRowThumbReady(found), 5000, 200);
    if (!found.isConnected) {
      const again = scan();
      if (again.rows.length) found = again.rows[0];
    }
    const before = countExactNameOutsideRow(dialog, found, targetName);
    console.log(`${tag} 🎯 命中文件名完全一致的素材 "${targetName}"，点击选中:`, found);
    simulateClick(found);
    const confirmed = !!(await fcWaitFor(() =>
      !dialog.isConnected || !fcIsVisible(dialog) || isAssetRowSelected(found) || countExactNameOutsideRow(dialog, found, targetName) > before,
      2000, 150));
    if (!confirmed) console.warn(`${tag} ⚠️ 未能确认预览区已显示 "${targetName}"（可能是界面结构变化），继续点击「添加到提示」`);

    // 单击行就直接关闭弹窗（直接添加）的情况
    if (!dialog.isConnected || !fcIsVisible(dialog)) {
      return { status: "selected", confirmed: true };
    }

    // ④ 点击「添加到提示 / Add to prompt」
    let addBtn = null;
    await fcWaitFor(() => {
      addBtn = findAddToPromptButton(dialog) ||
        findAddToPromptButton(document.querySelector(".cdk-overlay-container"), true);
      return addBtn && fcIsButtonEnabled(addBtn) ? addBtn : null;
    }, 3000, 150);
    if (!addBtn) {
      console.warn(`${tag} 已选中 "${targetName}"，但未找到「添加到提示」按钮`);
      return { status: "no_add_button", detail: "已选中图片，但未找到「添加到提示 / Add to prompt」按钮" };
    }
    const beforeChips = countAttachedReferenceChips();
    console.log(`${tag} 点击「${fcButtonLabel(addBtn)}」`);
    simulateClick(addBtn);
    await fcWaitFor(
      () => !dialog.isConnected || !fcIsVisible(dialog) || countAttachedReferenceChips() > beforeChips,
      3000,
      150
    );
    const dialogOpen = Boolean(dialog.isConnected && fcIsVisible(dialog));
    if (keepDialogOpen && dialogOpen) {
      const inp = findAssetSearchInput(dialog);
      if (inp && inp.value) setNativeInputValue(inp, "");
    }
    return { status: "selected", confirmed, dialogOpen };
  }

  // 关闭素材弹窗前清空搜索框，避免残留关键词影响下一次打开
  async function closeAssetPickerDialog(panelHint) {
    const dialog = findAssetPickerDialog(panelHint);
    const input = dialog ? findAssetSearchInput(dialog) : null;
    if (input && input.value) {
      setNativeInputValue(input, "");
      await delay(200);
    }
    if (dialog && fcIsVisible(dialog)) {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
      await delay(250);
    }
  }

  // ----------------------------------------------------
  // 帧模式首尾帧槽位定位与状态判定辅助函数
  // ----------------------------------------------------
  function isEndFrameTriggerText(el) {
    const txt = ((el?.textContent || "") + " " + (el?.getAttribute?.("aria-label") || "")).trim();
    return /(结束|結束|结尾|結尾|尾帧|尾幀|最后一帧|最後一幀|\bend\b|\blast\b)/i.test(txt);
  }

  function getFlowFrameTriggers(ingredientBar) {
    if (!ingredientBar) return { startTrigger: null, endTrigger: null, allTriggers: [] };
    const allTriggers = Array.from(ingredientBar.querySelectorAll(".frame-trigger"));
    if (allTriggers.length >= 2) {
      // 当首帧已挂载后，两槽位文本均变为 "cancel" / aria-label="图片素材"，不再包含“开始/结束”文字，
      // 因此双槽位模式下严格按 DOM 顺序区分：第 1 个为首帧，第 2 个为尾帧
      return { startTrigger: allTriggers[0], endTrigger: allTriggers[1], allTriggers };
    }
    if (allTriggers.length === 1) {
      const only = allTriggers[0];
      return isEndFrameTriggerText(only)
        ? { startTrigger: null, endTrigger: only, allTriggers }
        : { startTrigger: only, endTrigger: null, allTriggers };
    }
    return { startTrigger: null, endTrigger: null, allTriggers: [] };
  }

  function isFrameTriggerPopulated(slotEl) {
    if (!slotEl) return false;
    if (slotEl.querySelector("button.empty-chip")) return false;
    return !!slotEl.querySelector(
      "flow-image-ingredient-chip, img.chip-image, img, flow-tile, flow-media-tile, .chip-container, [role='img'], [style*='background-image']"
    ) || !!slotEl.querySelector("button:not(.empty-chip)");
  }

  async function attachReferenceImagesToPage(refImages) {
    if (!Array.isArray(refImages) || !refImages.length) return 0;
    const PANEL_SEL = ".cdk-overlay-pane, .flow-add-menu-dropdown-panel, .mat-mdc-menu-panel, [role='menu'], [role='dialog'], mat-dialog-container";
    const ensurePickerDialog = async () => {
      let dlg = findAssetPickerDialog(null);
      if (dlg && fcIsVisible(dlg)) return dlg;
      const addMenuBtn = document.querySelector(
        "flow-add-menu button.add-menu-trigger, flow-add-menu button, button.add-menu-trigger, button.add-ingredient-button"
      );
      if (!addMenuBtn) {
        const err = new Error("未找到 Flow 左下角添加素材 (+) 按钮");
        err.imageSelectionError = true;
        throw err;
      }
      simulateClick(addMenuBtn);
      for (let w = 0; w < 20; w++) {
        await delay(150);
        dlg = findAssetPickerDialog(null);
        if (!dlg) {
          const panels = Array.from(document.querySelectorAll(PANEL_SEL))
            .filter(p => fcIsVisible(p) && !p.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog"));
          if (panels.length) dlg = panels[panels.length - 1];
        }
        if (dlg && (findAssetSearchInput(dlg) || dlg.querySelector("flow-add-menu-asset-item, button.asset-item, img"))) {
          return dlg;
        }
      }
      return findAssetPickerDialog(null);
    };

    try {
      for (let idx = 0; idx < refImages.length; idx++) {
        if (isStopRequested) throw new Error("用户已停止任务");
        const img = refImages[idx];
        const exactTarget = getFilenameFromPath(img?.localImagePath || img?.path || "") || img?.targetName || img?.displayName || "";
        const imgKey = img?.primaryMediaKey || img?.id || "";
        const pickKey = (img?.displayName && exactTarget && isExactAssetNameMatch(exactTarget, img.displayName)) ? imgKey : "";
        const slotLabel = `参考图#${idx + 1}`;
        let attachedThisSlot = false;

        for (let attempt = 0; attempt < 2 && !attachedThisSlot; attempt++) {
          const beforeChips = countAttachedReferenceChips();
          const dlg = await ensurePickerDialog();
          if (!dlg) {
            const err = new Error(`${slotLabel}「${exactTarget}」打开 Flow 素材选择弹窗失败`);
            err.imageSelectionError = true;
            throw err;
          }
          if (exactTarget) {
            const pick = await selectAssetInPickerDialog(dlg, exactTarget, {
              imgKey: pickKey,
              slotLabel,
              keepDialogOpen: idx < refImages.length - 1
            });
            if (pick.status !== "selected") {
              if (attempt === 0) {
                await closeAssetPickerDialog(dlg);
                await delay(200);
                continue;
              }
              await closeAssetPickerDialog(dlg);
              const reason = pick.status === "not_found"
                ? `${slotLabel}「${exactTarget}」在 Flow 素材弹窗中未找到，请确认已上传至当前项目。`
                : `${slotLabel}「${exactTarget}」挂载失败（status=${pick.status}）。`;
              const err = new Error(reason);
              err.imageSelectionError = true;
              throw err;
            }
          }
          const okCount = await fcWaitFor(() => countAttachedReferenceChips() > beforeChips, 1500, 150);
          if (okCount) {
            attachedThisSlot = true;
          } else if (attempt === 1) {
            console.warn(`[FlowUI] [Ingredients] ⚠️ ${slotLabel} [${exactTarget}] 未观测到芯片数增加 (当前=${countAttachedReferenceChips()})`);
          }
        }
        await delay(120);
      }
    } finally {
      await closeAssetPickerDialog(null);
    }
    return countAttachedReferenceChips();
  }

  // ----------------------------------------------------
  // Google Flow 素材模式「语音 (Voice)」分类切换与自动搜索添加
  // ----------------------------------------------------
  function isAddMenuTabSelected(tab) {
    if (!tab) return false;
    if (tab.getAttribute?.("aria-selected") === "true") return true;
    const cls = String(tab.className || "");
    return /(?:^|\s)(side-nav-list-item-active|mdc-list-item--activated|selected|active)(?:\s|$)/i.test(cls);
  }

  function findAddMenuCategoryTab(dialog, category) {
    if (!dialog || typeof dialog.querySelectorAll !== "function") return null;
    const tabs = Array.from(dialog.querySelectorAll(
      "flow-add-menu-side-nav [role='tab'], flow-add-menu-side-nav mat-list-item, [role='tablist'] [role='tab']"
    ));
    if (!tabs.length) return null;
    const rules = {
      voice: { icons: ["voice_selection", "record_voice_over", "graphic_eq"], labelRe: /^(语音|語音|声音|聲音|voices?)$/i },
      all: { icons: ["dashboard"], labelRe: /^(全部|all)$/i },
      image: { icons: ["image", "photo"], labelRe: /^(图片|圖片|图像|圖像|images?)$/i },
    };
    const spec = rules[category];
    if (!spec) return null;
    for (const tab of tabs) {
      const iconText = String(tab.querySelector?.("mat-icon")?.textContent || "").trim().toLowerCase();
      if (iconText && spec.icons.includes(iconText)) return tab;
      const titleEl = tab.querySelector?.(".side-nav-list-item-title, [matlistitemtitle]");
      const titleText = String(titleEl?.textContent || "").trim();
      if (titleText && spec.labelRe.test(titleText)) return tab;
      const fullText = String(tab.textContent || "").replace(iconText, "").trim();
      if (fullText && spec.labelRe.test(fullText)) return tab;
    }
    return null;
  }

  async function ensureAddMenuCategoryTab(dialog, category) {
    const tab = findAddMenuCategoryTab(dialog, category);
    if (!tab) return false;
    if (isAddMenuTabSelected(tab)) return true;
    console.log(`[FlowUI][语音/分类] 点击素材弹窗左侧分类标签 -> ${category}`);
    simulateClick(tab);
    const ok = await fcWaitFor(() => {
      const fresh = findAddMenuCategoryTab(dialog, category);
      if (fresh && isAddMenuTabSelected(fresh)) return true;
      if (category === "voice" && dialog.querySelector?.(".asset-thumbnail-voice, flow-voice-preview-pane")) return true;
      return false;
    }, 2500, 150);
    return !!ok;
  }

  function extractVoiceOptionTitle(row) {
    if (!row) return "";
    const titleEl = row.querySelector?.(".asset-title");
    if (titleEl && (titleEl.textContent || "").trim()) return (titleEl.textContent || "").trim();
    const textBox = row.querySelector?.(".asset-text");
    if (textBox) {
      const firstSpan = textBox.querySelector?.("span");
      if (firstSpan && (firstSpan.textContent || "").trim()) return (firstSpan.textContent || "").trim();
    }
    return String(row.getAttribute?.("aria-label") || row.textContent || "").replace(/\s+/g, " ").trim();
  }

  function findVoiceOptionRows(dialog, voiceName) {
    if (!dialog || typeof dialog.querySelectorAll !== "function") return { rows: [], sampleNames: [] };
    const target = String(voiceName || "").trim();
    const targetLower = target.toLowerCase();
    const targetCompact = targetLower.replace(/[\s\-_]+/g, "");
    const rawOpts = Array.from(dialog.querySelectorAll(
      "flow-add-menu-asset-list button[role='option'].asset-item, flow-add-menu-asset-list [role='option'], button.asset-item[role='option'], button.asset-item"
    )).filter(fcIsVisible);
    const exact = [];
    const ciExact = [];
    const compactExact = [];
    const partial = [];
    const sampleNames = [];
    for (const opt of rawOpts) {
      const title = extractVoiceOptionTitle(opt);
      if (!title) continue;
      if (sampleNames.length < 10 && !sampleNames.includes(title)) sampleNames.push(title);
      const low = title.toLowerCase();
      const comp = low.replace(/[\s\-_]+/g, "");
      if (title === target) exact.push(opt);
      else if (low === targetLower) ciExact.push(opt);
      else if (targetCompact && comp === targetCompact) compactExact.push(opt);
      else if (targetLower && (low.startsWith(targetLower) || low.includes(targetLower))) partial.push(opt);
    }
    const rows = exact.length ? exact : (ciExact.length ? ciExact : (compactExact.length ? compactExact : partial));
    return { rows, sampleNames };
  }

  function hasVoiceChipAttached(voiceName = "") {
    const low = String(voiceName || "").trim().toLowerCase();
    const roots = [
      document.querySelector("flow-ingredient-bar.prompt-ingredient-bar, .prompt-ingredient-bar, flow-ingredient-bar"),
      document.querySelector("flow-rich-text-editor"),
    ].filter(Boolean);
    for (const r of roots) {
      if (r.querySelector("flow-voice-ingredient-chip, .voice-chip, [data-chip-type*='voice' i]")) return true;
      const icons = Array.from(r.querySelectorAll("mat-icon"));
      if (icons.some(ic => String(ic.textContent || "").trim() === "voice_selection")) return true;
      if (low && String(r.textContent || "").toLowerCase().includes(low)) return true;
    }
    return false;
  }

  async function attachVoiceToPage(voiceName, voiceStyle = "") {
    const cleanName = String(voiceName || "").trim();
    const cleanStyle = String(voiceStyle || "").trim();
    if (!cleanName) return false;
    const tag = `[FlowUI][语音挂载·${cleanName}]`;
    const PANEL_SEL = ".add-menu-popover-container, .flow-menu-panel, .cdk-overlay-pane, [role='dialog'], mat-dialog-container";

    const ensureAddMenuDialog = async () => {
      let dlg = findAssetPickerDialog(null);
      if (dlg && fcIsVisible(dlg)) return dlg;
      const addMenuBtn = document.querySelector(
        "flow-add-menu button.add-menu-trigger, flow-add-menu button, button.add-menu-trigger, button.add-ingredient-button"
      );
      if (!addMenuBtn) {
        throw new Error(`未找到 Flow 添加素材 (+) 按钮，无法添加语音「${cleanName}」（请确认当前为素材模式）`);
      }
      simulateClick(addMenuBtn);
      for (let w = 0; w < 20; w++) {
        await delay(150);
        dlg = findAssetPickerDialog(null);
        if (!dlg) {
          const panels = Array.from(document.querySelectorAll(PANEL_SEL))
            .filter(p => fcIsVisible(p) && !p.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog"));
          if (panels.length) dlg = panels[panels.length - 1];
        }
        if (dlg && (findAddMenuCategoryTab(dlg, "voice") || findAssetSearchInput(dlg))) {
          return dlg;
        }
      }
      return findAssetPickerDialog(null);
    };

    const dlg = await ensureAddMenuDialog();
    if (!dlg) {
      throw new Error(`未能打开 Flow 素材弹窗，无法添加语音「${cleanName}」`);
    }

    try {
      // 1. 点击左侧「语音」标签
      const switched = await ensureAddMenuCategoryTab(dlg, "voice");
      if (!switched) {
        console.warn(`${tag} 未检测到「语音」分类标签，尝试直接搜索...`);
      }
      await delay(250);

      // 2. 在「搜索资源」输入框输入语音名称
      const searchInput = findAssetSearchInput(dlg);
      if (searchInput) {
        console.log(`${tag} 在「搜索资源」输入语音名称: "${cleanName}"`);
        setNativeInputValue(searchInput, cleanName);
        await delay(350);
      }

      // 3. 查找匹配的语音项（支持虚拟滚动列表兜底）
      const scanVoice = () => findVoiceOptionRows(dlg, cleanName);
      let found = null;
      const hit = await fcWaitFor(() => {
        const s = scanVoice();
        return s.rows.length ? s : null;
      }, 5000, 200);
      if (hit) {
        await delay(200);
        const again = scanVoice();
        found = (again.rows.length ? again.rows : hit.rows)[0];
      }
      if (!found) {
        found = await scrollAssetListForTarget(dlg, scanVoice, 80);
      }
      if (!found && searchInput && searchInput.value) {
        // 清空搜索后再全表滚动兜底一次
        setNativeInputValue(searchInput, "");
        await delay(400);
        found = await scrollAssetListForTarget(dlg, scanVoice, 80);
      }
      if (!found) {
        const samples = scanVoice().sampleNames;
        throw new Error(
          `在 Flow「语音」列表中未找到语音「${cleanName}」` +
          (samples.length ? `（当前可见示例：${samples.slice(0, 6).join("、")}）` : "")
        );
      }

      // 4. 点击选中语音行，等待右侧预览详情与「添加到提示」按钮就绪
      try { found.scrollIntoView?.({ block: "center", inline: "nearest" }); } catch (_) {}
      console.log(`${tag} 🎯 命中语音项「${extractVoiceOptionTitle(found)}」，点击选中`);
      simulateClick(found);
      await delay(250);

      // 5. 若配置了「自定义演绎风格」，填入右侧 performance-input
      if (cleanStyle) {
        const perfInput = await fcWaitFor(() =>
          dlg.querySelector?.("flow-voice-preview-pane textarea.performance-input, textarea.performance-input, textarea[id*='performance' i]"),
          2000, 150
        );
        if (perfInput) {
          console.log(`${tag} 填入自定义演绎风格: "${cleanStyle.slice(0, 40)}"`);
          setNativeInputValue(perfInput, cleanStyle);
          await delay(150);
        }
      }

      // 6. 点击右侧「添加到提示」按钮
      if (!dlg.isConnected || !fcIsVisible(dlg)) {
        console.log(`${tag} ✅ 点击语音后弹窗已自动关闭并添加到提示`);
        return true;
      }
      let addBtn = null;
      await fcWaitFor(() => {
        addBtn =
          dlg.querySelector?.("flow-add-menu-detail-pane button.detail-add-to-prompt-btn, button.detail-add-to-prompt-btn") ||
          findAddToPromptButton(dlg, true) ||
          findAddToPromptButton(document.querySelector(".cdk-overlay-container"), true);
        return addBtn && fcIsButtonEnabled(addBtn) ? addBtn : null;
      }, 3000, 150);

      if (!addBtn) {
        throw new Error(`已选中语音「${cleanName}」，但未找到「添加到提示」按钮`);
      }
      const beforeChips = countAttachedReferenceChips();
      console.log(`${tag} 点击「${fcButtonLabel(addBtn)}」添加到提示`);
      simulateClick(addBtn);
      await fcWaitFor(
        () => !dlg.isConnected || !fcIsVisible(dlg) || countAttachedReferenceChips() > beforeChips || hasVoiceChipAttached(cleanName),
        3500, 150
      );
      console.log(`${tag} ✅ 语音已添加到提示！`);
      return true;
    } finally {
      // 清空搜索并将侧栏切回「全部」，避免下一条任务搜图时仍停留在「语音」标签
      if (dlg && dlg.isConnected && fcIsVisible(dlg)) {
        const inp = findAssetSearchInput(dlg);
        if (inp && inp.value) setNativeInputValue(inp, "");
        await ensureAddMenuCategoryTab(dlg, "all");
        await closeAssetPickerDialog(dlg);
      }
    }
  }

  // ----------------------------------------------------
  // 自动化关联素材原料：首帧 / 尾帧注入 (帧模式) 或素材模式
  // ----------------------------------------------------
  async function attachImageToPage(image, footageType, slotRole = "start") {
    if (!image) return;
    const isEndRole = slotRole === "end";
    const slotLabel = isEndRole ? "尾帧" : "首帧";
    const imgName = image.displayName || "";
    const imgSrc = image.src || "";
    const imgKey = image.primaryMediaKey || image.id || "";
    const isFrameMode = isEndRole || footageType === "VIDEO_FRAMES";

    console.log(`[FlowUI] 正在关联${slotLabel}素材: Name="${imgName}", Key="${imgKey}", Mode="${footageType}", Slot="${slotRole}"`);

    // 0. 尝试全局 store 注入兜底 (兼容 Flow 早先架构；仅在真正挂载到对应槽位后才返回)
    try {
      if (window.promptBoxStore && typeof window.promptBoxStore.getState === "function") {
        const store = window.promptBoxStore.getState();
        if (store.actions && typeof store.actions.addImageIngredient === "function") {
          console.log(`[FlowUI] 通过 promptBoxStore.addImageIngredient 注入${slotLabel}素材原料`);
          store.actions.addImageIngredient({
            imageId: imgKey || imgName,
            preferredIngredientType: isEndRole ? "LAST_FRAME" : (isFrameMode ? "FIRST_FRAME" : "REFERENCE"),
            source: "PLUS_BUTTON"
          });
          await delay(300);
          if (verifyImageAttached(image, footageType, slotRole)) {
            return;
          }
        }
      }
    } catch (storeErr) {
      console.warn("[FlowUI] promptBoxStore.addImageIngredient 失败:", storeErr);
    }

    // 1. 核心通道：通过 flow-ingredient-bar 的首帧 / 尾帧槽位 (.frame-trigger) 注入
    let ingredientBar = document.querySelector("flow-ingredient-bar.prompt-ingredient-bar, .prompt-ingredient-bar, flow-ingredient-bar");
    if (!ingredientBar && isFrameMode) {
      for (let w = 0; w < 8 && !ingredientBar; w++) {
        await delay(150);
        ingredientBar = document.querySelector("flow-ingredient-bar.prompt-ingredient-bar, .prompt-ingredient-bar, flow-ingredient-bar");
      }
    }
    if (ingredientBar) {
      let { startTrigger, endTrigger } = getFlowFrameTriggers(ingredientBar);
      if (isEndRole && !endTrigger) {
        for (let w = 0; w < 8 && !endTrigger; w++) {
          await delay(150);
          ingredientBar = document.querySelector("flow-ingredient-bar.prompt-ingredient-bar, .prompt-ingredient-bar, flow-ingredient-bar") || ingredientBar;
          ({ startTrigger, endTrigger } = getFlowFrameTriggers(ingredientBar));
        }
      }
      const targetTrigger = isEndRole ? endTrigger : startTrigger;
      if (targetTrigger) {
        // 严格只检查当前目标槽位自身是否已挂载图片（绝不用 ingredientBar.querySelector("img")，否则首帧有图会误判尾帧已有图！）
        if (isFrameTriggerPopulated(targetTrigger)) {
          console.log(`[FlowUI] ${slotLabel}槽位中已挂载图片，无需重复点击${slotLabel}按钮:`, imgName);
          return;
        }

        const emptyChipBtn = targetTrigger.querySelector("button.empty-chip");
        const slotBtn = emptyChipBtn || targetTrigger.querySelector("button");
        if (slotBtn && (isEndRole || !isEndFrameTriggerText(slotBtn))) {
          console.log(`[FlowUI] 点击${slotLabel}触发器按钮弹出媒体选择面板...`);
          simulateClick(slotBtn);

          // 轮询等待媒体弹窗展开 (最多等待 3 秒)
          let overlayPanel = null;
          for (let w = 0; w < 20; w++) {
            await delay(150);
            const panels = Array.from(document.querySelectorAll(
              ".cdk-overlay-pane:not(:empty), .cdk-overlay-container .cdk-overlay-pane, [role='dialog'], [role='menu'], mat-dialog-container"
            )).filter(p => p.offsetWidth > 0 && p.offsetHeight > 0 && !p.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog"));
            if (panels.length) {
              overlayPanel = panels[panels.length - 1];
              const items = overlayPanel.querySelectorAll("flow-grid-tile-container, flow-image-tile, flow-tile, flow-media-tile, button:has(img), img");
              if (items.length > 0 || findAssetSearchInput(overlayPanel)) break;
            }
          }

          if (overlayPanel) {
            console.log(`[FlowUI] 成功检测到${slotLabel}素材选择弹层面板，开始匹配素材...`);

            // ★ 新版精确选图：搜索框过滤 / 逐屏滚动 + 文件名完全一致（素材很多时也不会选不到或选错）
            const exactTarget = getFilenameFromPath(image.localImagePath || "") || image.targetName || imgName;
            if (exactTarget) {
              // 媒体 ID 只有在它确实属于目标文件名时才可信（导入时可能是模糊匹配到的其它图片的 ID）
              const pickKey = (image.displayName && isExactAssetNameMatch(exactTarget, image.displayName)) ? imgKey : "";
              const pick = await selectAssetInPickerDialog(overlayPanel, exactTarget, { imgKey: pickKey, slotLabel });
              if (pick.status === "selected") {
                // 等待弹层完全关闭并完成芯片挂载渲染（避免紧接着点击尾帧槽位时被残余遮罩拦截）
                for (let cw = 0; cw < 6; cw++) {
                  await delay(150);
                  if (!findAssetPickerDialog(null) && verifyImageAttached(image, footageType, slotRole)) break;
                }
                if (verifyImageAttached(image, footageType, slotRole)) {
                  console.log(`[FlowUI] ✅ ${slotLabel}素材 [${exactTarget}] 已精确选中并挂载成功！`);
                } else {
                  console.warn(`[FlowUI] ⚠️ 已在弹窗中精确选中${slotLabel} [${exactTarget}]，暂未检测到挂载芯片，交由提交前复核处理`);
                }
                return;
              }
              // 弹窗显示了文件名但确实找不到该图 / 找到了却无法添加：明确报错，绝不退回模糊匹配去选一张错误的图
              const isRealFileName = looksLikeAssetFileName(exactTarget);
              if (isRealFileName && (pick.status === "not_found" || pick.status === "no_add_button")) {
                await closeAssetPickerDialog(overlayPanel);
                const reason = pick.status === "not_found"
                  ? `${slotLabel}图片「${exactTarget}」在 Flow 素材选择弹窗中未找到（已用「搜索资源」搜索并滚动整个列表）。请确认该图片已上传到当前浏览器的 Flow 项目且文件名未改变。`
                  : `${slotLabel}图片「${exactTarget}」已找到，但无法点击「添加到提示」。`;
                const err = new Error(reason + (pick.detail ? `（${pick.detail}）` : ""));
                err.imageSelectionError = true;
                throw err;
              }
              console.warn(`[FlowUI] ${slotLabel}精确选图未完成 (status=${pick.status})，退回旧版匹配逻辑`);
              if (!overlayPanel.isConnected || !fcIsVisible(overlayPanel)) {
                overlayPanel = findAssetPickerDialog(null) || overlayPanel;
              }
            }

            // 在弹层中查找匹配的图片素材卡片
            const candidateItems = Array.from(overlayPanel.querySelectorAll(
              "flow-grid-tile-container, flow-image-tile, flow-tile, flow-media-tile, " +
              "[data-tile-id], [data-media-id], .media-item, [role='option'], mat-option, " +
              ".tile-row > div, button:has(img), div:has(> img)"
            ));

            let matchedCard = null;
            for (const item of candidateItems) {
              const itemImg = item.querySelector("img");
              const itemDisplayName = extractTileDisplayName(item, itemImg);
              const itemTitle = item.getAttribute("title") || item.querySelector("[title]")?.getAttribute("title") || "";
              const itemAlt = itemImg?.getAttribute("alt") || "";
              const itemAria = item.getAttribute("aria-label") || "";
              const itemText = item.textContent || "";
              const itemId = itemImg?.dataset?.mediaId || item.dataset?.mediaId || item.dataset?.tileId || "";

              if (imgKey && itemId && (imgKey === itemId || itemId.includes(imgKey) || imgKey.includes(itemId))) {
                matchedCard = item;
                break;
              }
              if (imgName && (isImageNameMatch(imgName, itemDisplayName) || isImageNameMatch(imgName, itemTitle) || isImageNameMatch(imgName, itemAlt) || isImageNameMatch(imgName, itemAria) || isImageNameMatch(imgName, itemText))) {
                matchedCard = item;
                break;
              }
            }

            // 如果名字未精确匹配，尝试在所有带 img 的卡片中寻找文件名子串
            if (!matchedCard) {
              const allImgTiles = Array.from(overlayPanel.querySelectorAll("flow-grid-tile-container, flow-image-tile, button:has(img), div:has(> img)"));
              for (const tile of allImgTiles) {
                const tName = extractTileDisplayName(tile, tile.querySelector("img"));
                if (imgName && tName && isImageNameMatch(imgName, tName)) {
                  matchedCard = tile;
                  break;
                }
              }
            }

            // 如果仍未匹配，且弹窗中只有少量图片（仅单首帧无尾帧误选风险时），兜底选取第一张图片素材
            if (!matchedCard && !isEndRole && candidateItems.length > 0) {
              const firstTile = overlayPanel.querySelector("flow-grid-tile-container:has(img), flow-image-tile, button:has(img)");
              if (firstTile && candidateItems.length <= 2) {
                console.log("[FlowUI] 弹窗中候选较少，选用第一张素材:", firstTile);
                matchedCard = firstTile;
              }
            }

            if (matchedCard) {
              console.log(`[FlowUI] 🎯 在${slotLabel}媒体面板中匹配到素材 [${imgName}]，触发选中点击！`);
              const clickTarget = matchedCard.querySelector("button, img, .container") || matchedCard;
              simulateClick(clickTarget);

              await delay(400);

              // 自动检测并点击弹层中的确认/添加按钮
              const allButtons = Array.from(document.querySelectorAll(
                ".cdk-overlay-container button, mat-dialog-actions button, .mat-mdc-dialog-actions button, .cdk-overlay-pane button"
              )).filter(btn => {
                if (btn.disabled || btn.getAttribute("aria-disabled") === "true") return false;
                const t = (btn.textContent || "").trim();
                const aria = (btn.getAttribute("aria-label") || "").trim();
                if (/^(取消|关闭|關閉|Cancel|Close|Dismiss)$/i.test(t) || /^(取消|关闭|關閉|Cancel|Close|Dismiss)$/i.test(aria)) return false;
                if (/(确认|确定|確認|確定|选择|選取|選擇|添加|新增|完成|使用|插入|首帧|初始影格|尾帧|结束帧|結束影格|Confirm|Select|Add|Done|OK|Apply|Insert)/i.test(t) ||
                    /(确认|确定|確認|確定|选择|選取|選擇|添加|新增|完成|使用|插入|首帧|初始影格|尾帧|结束帧|結束影格|Confirm|Select|Add|Done|OK|Apply|Insert)/i.test(aria)) return true;
                if (btn.closest("mat-dialog-actions, .mat-mdc-dialog-actions") && (btn.classList.contains("primary") || btn.classList.contains("flow-button-primary") || btn.classList.contains("mat-mdc-unelevated-button") || btn.classList.contains("mat-primary"))) return true;
                return false;
              });

              if (allButtons.length > 0) {
                const actionBtn = allButtons.find(b => /(确认|确定|確認|確定|选择|選取|選擇|添加|新增|完成|使用|首帧|初始影格|尾帧|结束帧|結束影格|Confirm|Select|Add|Done|OK|Apply)/i.test((b.textContent || "") + (b.getAttribute("aria-label") || ""))) || allButtons[allButtons.length - 1];
                console.log(`[FlowUI] 🎯 自动点击媒体选择弹窗确认按钮: "${(actionBtn.textContent || actionBtn.getAttribute('aria-label') || '').trim()}"`);
                simulateClick(actionBtn);
                await delay(500);
              }

              await delay(300);
              if (verifyImageAttached(image, footageType, slotRole)) {
                console.log(`[FlowUI] ✅ ${slotLabel}素材挂载成功！`);
                return;
              }
            }

            // 如果弹窗仍未关闭，按 Escape 关闭弹层
            const stillOpen = !!document.querySelector(".cdk-overlay-pane:not(:empty) [role='dialog'], mat-dialog-container");
            if (stillOpen) {
              document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
              await delay(250);
            }
          }
        }
      }
    }

    // 尾帧必须精准挂载到第 2 个 .frame-trigger 槽位，绝不能退回左下角「+」菜单或编辑器粘贴（否则会变成参考图或覆盖首帧）
    if (isEndRole) {
      console.warn(`[FlowUI] ⚠️ 未能通过尾帧槽位 (.frame-trigger[1]) 挂载尾帧图片 [${imgName}]`);
      return;
    }

    // 2. 备选通道：输入框左下角加号菜单 (flow-add-menu)
    const addMenuBtn = document.querySelector("flow-add-menu button.add-menu-trigger, flow-add-menu button, button.add-menu-trigger, button.add-ingredient-button");
    if (addMenuBtn) {
      console.log("[FlowUI] 尝试点击输入框左下角加号菜单添加素材...");
      simulateClick(addMenuBtn);

      const exactTarget = getFilenameFromPath(image.localImagePath || "") || image.targetName || imgName;
      const PANEL_SEL = ".cdk-overlay-pane, .flow-add-menu-dropdown-panel, .mat-mdc-menu-panel, [role='menu'], [role='dialog'], mat-dialog-container";
      const OPT_SEL = "[role='menuitem'], [role='option'], button, .flow-add-menu-dropdown-option-text, span";
      const visiblePanels = () => Array.from(document.querySelectorAll(PANEL_SEL))
        .filter(p => fcIsVisible(p) && !p.closest("#flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog"));
      // 在菜单中查找目标素材：优先「文件名完全一致」，其次沿用旧的模糊匹配；点击目标取最近的可点击祖先（菜单项 / 按钮）
      const findOption = () => {
        let fuzzy = null;
        for (const panel of visiblePanels()) {
          for (const opt of panel.querySelectorAll(OPT_SEL)) {
            if (!fcIsVisible(opt)) continue;
            const names = [opt.textContent || "", opt.getAttribute("aria-label") || "", opt.getAttribute("title") || ""];
            opt.querySelectorAll("img[alt], [title], [aria-label]").forEach(n => names.push(n.getAttribute("alt") || n.getAttribute("title") || n.getAttribute("aria-label") || ""));
            const exact = exactTarget && names.some(n => isExactAssetNameMatch(exactTarget, String(n).trim()));
            if (exact) return { opt, panel, exact: true };
            if (!fuzzy && imgName && names.some(n => isImageNameMatch(imgName, n))) fuzzy = { opt, panel, exact: false };
          }
        }
        return fuzzy;
      };

      // 轮询等待菜单 / 弹窗渲染（最多 3 秒），菜单内容异步加载时 350ms 往往还没出现素材列表
      let hit = null;
      let pickerDialog = null;
      for (let w = 0; w < 15 && !hit; w++) {
        await delay(200);
        hit = findOption();
        if (!hit) {
          pickerDialog = findAssetPickerDialog(null);
          if (pickerDialog && findAssetSearchInput(pickerDialog)) break;
        }
      }

      // 「+」打开的是素材选择弹窗（带搜索框 /「添加到提示」按钮）：走精确选图流程（会点击「添加到提示」）
      if (!hit || (pickerDialog && findAddToPromptButton(pickerDialog, true))) {
        pickerDialog = pickerDialog || findAssetPickerDialog(null);
        if (pickerDialog && exactTarget) {
          const pickKey = (image.displayName && isExactAssetNameMatch(exactTarget, image.displayName)) ? imgKey : "";
          const pick = await selectAssetInPickerDialog(pickerDialog, exactTarget, { imgKey: pickKey, slotLabel: "参考图" });
          if (pick.status === "selected") {
            console.log(`[FlowUI] ✅ 通过素材选择弹窗添加参考图 [${exactTarget}]`);
            await delay(400);
            return;
          }
          console.warn(`[FlowUI] 素材选择弹窗中未能添加 [${exactTarget}] (status=${pick.status})`);
          await closeAssetPickerDialog(pickerDialog);
        }
      }

      if (hit) {
        const CLICKABLE = "[role='menuitem'], [role='option'], button, a[href], [tabindex]";
        let clickEl = hit.opt;
        const anc = hit.opt.closest(CLICKABLE);
        if (anc && hit.panel.contains(anc) && anc !== hit.panel) clickEl = anc;
        console.log(`[FlowUI] 在素材菜单中找到${hit.exact ? "文件名完全一致的" : "匹配"}素材: ${(hit.opt.textContent || "").trim()}，点击添加`);
        simulateClick(clickEl);
        await delay(300);
        // 部分版本点击素材后会弹出「添加到提示」确认，自动点击
        const confirmDlg = findAssetPickerDialog(null);
        const confirmBtn = confirmDlg ? findAddToPromptButton(confirmDlg, true) : null;
        if (confirmBtn && fcIsButtonEnabled(confirmBtn)) {
          console.log(`[FlowUI] 点击「${fcButtonLabel(confirmBtn)}」`);
          simulateClick(confirmBtn);
          await delay(400);
        }
        await delay(300);
        return;
      }
      console.warn(`[FlowUI] ⚠️ 「+」菜单中未找到素材 [${exactTarget || imgName}]`);
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
      await delay(200);
    }

    // 3. 备选策略：Base64 图片文件拖拽/粘贴注入
    if (imgSrc && imgSrc.startsWith("data:image/")) {
      try {
        console.log("[FlowUI] 尝试通过原生 Clipboard/Paste 事件注入图片 File...");
        const targetEditor = document.querySelector(".prompt-ingredient-bar .frame-trigger:first-of-type") ||
                             document.querySelector("flow-rich-text-editor div.ProseMirror") || 
                             document.querySelector("div.ProseMirror[contenteditable='true']");
        if (targetEditor) {
          const byteString = atob(imgSrc.split(",")[1]);
          const mimeString = imgSrc.split(",")[0].split(":")[1].split(";")[0];
          const ab = new ArrayBuffer(byteString.length);
          const ia = new Uint8Array(ab);
          for (let i = 0; i < byteString.length; i++) {
            ia[i] = byteString.charCodeAt(i);
          }
          const blob = new Blob([ab], { type: mimeString });
          const file = new File([blob], imgName || "ingredient.png", { type: mimeString });

          const dt = new DataTransfer();
          dt.items.add(file);

          const dropEvent = new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt });
          targetEditor.dispatchEvent(dropEvent);

          const pasteEvent = new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt });
          targetEditor.dispatchEvent(pasteEvent);
          console.log("[FlowUI] 已向目标区域派发 File 注入事件");
          await delay(400);
        }
      } catch (fileErr) {
        console.warn("[FlowUI] File drop/paste 注入异常:", fileErr);
      }
    }
  }

  // 校验当前页面输入区域是否已成功挂载所要求的素材图片（按 slotRole="start"|"end" 严格独立校验）
  function verifyImageAttached(image, footageType, slotRole = "start") {
    if (!image || (!image.displayName && !image.src && !image.primaryMediaKey && !image.localImagePath)) {
      return true; // 未指定图片（纯文本或未设尾帧），直接放行
    }

    const isEndRole = slotRole === "end";
    const isFrameMode = isEndRole || footageType === "VIDEO_FRAMES";
    const ingredientBar = document.querySelector("flow-ingredient-bar.prompt-ingredient-bar, .prompt-ingredient-bar, flow-ingredient-bar");

    // 尾帧严格按第 2 个 .frame-trigger 槽位独立校验，绝不因首帧或编辑器中有图而误判通过
    if (isEndRole) {
      if (ingredientBar) {
        const { endTrigger } = getFlowFrameTriggers(ingredientBar);
        return isFrameTriggerPopulated(endTrigger);
      }
      try {
        if (window.promptBoxStore && typeof window.promptBoxStore.getState === "function") {
          const store = window.promptBoxStore.getState();
          if (store && (store.endFrame || store.lastFrame || (store.frames && (store.frames.end || store.frames.last)))) {
            return true;
          }
        }
      } catch (_) {}
      return false;
    }

    // 首帧在帧模式下且页面存在首帧槽位时，严格按首帧槽位独立校验
    if (isFrameMode && ingredientBar) {
      const { startTrigger } = getFlowFrameTriggers(ingredientBar);
      if (startTrigger) {
        return isFrameTriggerPopulated(startTrigger);
      }
    }

    // 1. 优先检查 flow.promptBoxStore 全局状态（如可用）
    try {
      if (window.promptBoxStore && typeof window.promptBoxStore.getState === "function") {
        const store = window.promptBoxStore.getState();
        if (store) {
          const ingredients = store.ingredients || store.imageIngredients || store.frames || [];
          if (Array.isArray(ingredients) && ingredients.length > 0) {
            return true;
          }
          if (store.startFrame || store.firstFrame || (store.frames && (store.frames.start || store.frames.first))) {
            return true;
          }
        }
      }
    } catch (e) {
      console.warn("[FlowUI] 检查 promptBoxStore 异常:", e);
    }

    // 2. 检查 DOM: flow-ingredient-bar / .prompt-ingredient-bar（素材/参考图模式）
    if (ingredientBar) {
      const hasChipOrImg = !!ingredientBar.querySelector(
        "img, flow-tile, flow-media-tile, flow-ingredient-chip, flow-image-ingredient-chip, .ingredient-chip, mat-chip, .chip-container, button[aria-label*='移除'], button[aria-label*='删除'], button[aria-label*='刪除'], button[aria-label*='Remove' i]"
      );
      if (hasChipOrImg) return true;

      const barTitle = extractTileDisplayName(ingredientBar, ingredientBar.querySelector("img"));
      const barText = ingredientBar.textContent || "";
      if (image.displayName && (isImageNameMatch(image.displayName, barTitle) || isImageNameMatch(image.displayName, barText))) {
        return true;
      }
    }

    // 3. 检查富文本编辑器 (flow-rich-text-editor) 是否内嵌素材胶囊
    const editorChips = document.querySelectorAll("flow-rich-text-editor [data-chip-type], flow-rich-text-editor .ingredient-chip, flow-rich-text-editor img");
    if (editorChips.length > 0) {
      return true;
    }

    // 4. 新版界面：参考图以芯片形式内嵌在提示词编辑器 (ProseMirror) 中，或显示在输入框容器内的缩略图
    try {
      const ed = document.querySelector("flow-rich-text-editor div.ProseMirror") || document.querySelector("div.ProseMirror[contenteditable='true']");
      if (ed) {
        if (ed.querySelector("img, [contenteditable='false'], [data-media-id], [data-ingredient-id], [style*='background-image']")) return true;
        const view = ed.pmViewDesc && ed.pmViewDesc.view;
        if (view) {
          let hasAtom = false;
          view.state.doc.descendants(node => {
            if (hasAtom) return false;
            if (node.isInline && !node.isText && !/hard_?break/i.test(node.type.name)) { hasAtom = true; return false; }
            return true;
          });
          if (hasAtom) return true;
        }
        const promptRoot = ed.closest("flow-prompt-box, .prompt-box-container, .prompt-box, form");
        if (promptRoot) {
          const thumbs = Array.from(promptRoot.querySelectorAll("img")).filter(i => fcIsVisible(i) && !i.closest("button.generate-icon-button, flow-generate-icon-button"));
          if (thumbs.length) return true;
        }
      }
    } catch (_) {}

    return false;
  }

  // 精准定位 Google Flow 底部提示词框的发送/生成按钮 (包含 <mat-icon>arrow_forward</mat-icon> 或 generate-icon-button)
  // 严格限定在当前提示词框 (.base-prompt-box / flow-prompt-box) 内优先查找，并排除插件自身 UI、弹层、首帧槽位、设置与智能体开关
  function findFlowGenerateButton() {
    const isRejectedBtn = (el) => {
      if (!el || !el.isConnected) return true;
      if (el.closest?.("#flow-batch-root, #flow-batch-overlay, #flow-import-dialog, #flow-alarm-dialog, .cdk-overlay-container")) return true;
      if (el.closest?.(".frame-trigger, flow-agent-mode-switch, flow-add-menu")) return true;
      if (el.classList?.contains("settings-trigger-button") || el.classList?.contains("empty-chip") || el.classList?.contains("add-menu-trigger")) return true;
      return false;
    };
    const isVisible = (el) => {
      if (isRejectedBtn(el)) return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && getComputedStyle(el).visibility !== "hidden" && getComputedStyle(el).display !== "none";
    };
    const hasSubmitIcon = (b) => Array.from(b.querySelectorAll("mat-icon, .google-symbols"))
      .some(ic => /^(arrow_forward|arrow_upward|send|play_arrow|auto_awesome|spark)$/i.test((ic.textContent || "").trim()));

    const editor = document.querySelector("flow-rich-text-editor div.ProseMirror") ||
                   document.querySelector("div.ProseMirror[contenteditable='true']");
    const promptRoot = editor?.closest("flow-prompt-box, .base-prompt-box, .prompt-box-container, .prompt-box, form") ||
                       document.querySelector("flow-prompt-box, .base-prompt-box, .prompt-box-container, .prompt-box") ||
                       document;
    const submitZone = promptRoot.querySelector?.(".submit-controls, .submit-button-slot, .bottom-controls") || promptRoot;

    // 优先级 1: 当前提示词框内部明确带有 generate-icon-button 或位于 flow-generate-icon-button 内的 button
    const localDirect = Array.from(promptRoot.querySelectorAll("button.generate-icon-button, flow-generate-icon-button button")).filter(b => !isRejectedBtn(b));
    const visLocalDirect = localDirect.find(b => isVisible(b) && hasSubmitIcon(b)) || localDirect.find(isVisible);
    if (visLocalDirect) return visLocalDirect;

    // 优先级 2: 在 .submit-controls / .bottom-controls 内查找带提交图标或 type="submit" / 开始生成 aria-label 的可见按钮
    const zoneButtons = Array.from(submitZone.querySelectorAll("button")).filter(isVisible);
    const zoneSubmitHit =
      zoneButtons.find(b => hasSubmitIcon(b) && (b.getAttribute("type") === "submit" || /(开始生成|開始產生|開始生成|generate|start\s*generat)/i.test(b.getAttribute("aria-label") || ""))) ||
      zoneButtons.find(b => Array.from(b.querySelectorAll("mat-icon, .google-symbols")).some(ic => (ic.textContent || "").trim() === "arrow_forward")) ||
      zoneButtons.find(b => b.getAttribute("type") === "submit");
    if (zoneSubmitHit) return zoneSubmitHit;

    // 优先级 3: 全局查找 flow-generate-icon-button / button.generate-icon-button（按视口靠下优先）
    const globalDirect = Array.from(document.querySelectorAll("button.generate-icon-button, flow-generate-icon-button button")).filter(isVisible);
    if (globalDirect.length > 0) {
      globalDirect.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
      return globalDirect.find(hasSubmitIcon) || globalDirect[0];
    }

    // 优先级 4: 全局通过内部 <mat-icon>arrow_forward</mat-icon> 精准反查父级 button（取页面最底部按钮）
    const globalArrowBtns = Array.from(document.querySelectorAll("mat-icon, .google-symbols"))
      .filter(ic => (ic.textContent || "").trim() === "arrow_forward")
      .map(ic => ic.closest("button"))
      .filter(btn => btn && isVisible(btn));
    if (globalArrowBtns.length > 0) {
      globalArrowBtns.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
      return globalArrowBtns[0];
    }

    // 优先级 5: 精确匹配生成按钮的 aria-label 或 type="submit"（绝不模糊匹配“开始”，防止误点首帧槽位）
    const exactSelectors = [
      "button[type='submit'][aria-label='开始生成']",
      "button[type='submit'][aria-label='開始產生']",
      "button[type='submit'][aria-label='開始生成']",
      "button[aria-label='开始生成']",
      "button[aria-label='開始產生']",
      "button[aria-label='開始生成']",
      "button[aria-label='Start generating' i]",
      "button[aria-label='Generate' i]",
      "button[type='submit']"
    ];
    for (const sel of exactSelectors) {
      const found = Array.from(promptRoot.querySelectorAll(sel)).filter(isVisible);
      if (found.length > 0) return found[found.length - 1];
    }

    return localDirect[0] || null;
  }

  // 把光标移到提示词编辑器末尾（折叠选区），确保随后从「+」菜单插入的图片芯片不会替换掉已填入的文本
  function placeCaretAtEditorEnd(editor) {
    if (!editor) return;
    try { editor.focus(); } catch (_) {}
    try {
      const view = editor.pmViewDesc && editor.pmViewDesc.view;
      if (view) {
        const SelCls = view.state.selection.constructor;
        if (SelCls && typeof SelCls.atEnd === "function") {
          view.dispatch(view.state.tr.setSelection(SelCls.atEnd(view.state.doc)));
          return;
        }
      }
    } catch (_) {}
    try {
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(editor);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
    } catch (_) {}
  }

  // 挂图后复核提示词是否仍在编辑器中（个别界面插入芯片时会替换选区），丢失则在末尾补回，绝不覆盖已插入的图片芯片
  function ensurePromptTextPresent(editor, finalPrompt) {
    if (!editor || !finalPrompt) return;
    const norm = s => String(s || "").replace(/\s+/g, "");
    const probe = norm(finalPrompt).slice(0, 40);
    if (!probe || norm(editor.textContent).includes(probe)) return;
    console.warn("[FlowUI] ⚠️ 挂载图片后提示词丢失，正在编辑器末尾补回提示词（保留图片芯片）...");
    placeCaretAtEditorEnd(editor);
    let ok = false;
    try {
      const view = editor.pmViewDesc && editor.pmViewDesc.view;
      if (view) {
        view.dispatch(view.state.tr.insertText(finalPrompt.replace(/\n+/g, " ")));
        ok = true;
      }
    } catch (_) {}
    if (!ok) {
      try { ok = document.execCommand("insertText", false, finalPrompt); } catch (_) {}
    }
    editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: finalPrompt }));
    editor.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // 注入提示词至 ProseMirror 并触发 Angular 提交
  async function submitTaskToPage(params) {
    const { image, referenceImages, endImage, voiceName, voiceStyle, lineText, presetBefore, presetAfter, footageType, count, duration, rowIndex, lineIndex, resolution, aspectRatio, videoModel } = params;

    // 关键步骤 0：在准备填入新任务之前，先点击右上角“清除提示” (✕) 按钮，彻底清空上一任务遗留的图片和描述词！
    await clearFlowPromptBox(`任务 #${rowIndex + 1}-${lineIndex + 1} 提交前清空旧内容`);

    const refImgList = Array.isArray(referenceImages)
      ? referenceImages.filter(r => r && (r.displayName || r.src || r.primaryMediaKey || r.localImagePath || r.path))
      : [];
    const hasEndImageToAttach = !!(endImage && (endImage.displayName || endImage.src || endImage.primaryMediaKey || endImage.localImagePath));
    const hasImageToAttach = !!(image && (image.displayName || image.src || image.primaryMediaKey || image.localImagePath));
    const targetVoiceName = String(voiceName || "").trim();
    const targetVoiceStyle = String(voiceStyle || "").trim();

    // 1. 同步视频尺寸比例、分辨率、视频类型(帧/素材)、输出数量与生成模型（存在尾帧时强制使用 VIDEO_FRAMES 帧模式）
    const targetRes = resolution || state.settings.resolution || "VIDEO_RESOLUTION_720P";
    const targetAspect = aspectRatio || state.settings.aspectRatio || "ASPECT_RATIO_9_16";
    const targetModel = (videoModel && videoModel !== "VIDEO_REFERENCES" ? videoModel : null) || state.settings.videoModel || "omni_1_2_flash";
    const targetFootage = hasEndImageToAttach ? "VIDEO_FRAMES" : (footageType || state.settings.footageType || (targetVoiceName ? "VIDEO_REFERENCES" : "VIDEO_FRAMES"));
    const useMultiRefFlow = !hasEndImageToAttach && targetFootage === "VIDEO_REFERENCES" && refImgList.length > 0;
    const targetCount = count || state.settings.defaultCount || 1;

    // 关键修复 1：先同步页面设置（切换到目标模式如“帧”模式），确保 flow-ingredient-bar 显示出首尾帧槽位，且设置切换不会清除刚挂载的图片！
    try {
      await syncPageVideoSettings({
        resolution: targetRes,
        aspectRatio: targetAspect,
        videoModel: targetModel,
        footageType: targetFootage,
        count: targetCount,
        duration: duration
      });
    } catch (settErr) {
      throw settErr;
    }

    // 提交前清理历史弹窗与遮罩，确保输入框与按钮处于可交互视口
    await cleanupPageOverlays();

    // 关键修复 2：图片改为在「填入提示词之后」再挂载。
    //   新版 Flow 界面（输入框带「智能体」按钮、无 flow-ingredient-bar）里，从左下角「+」菜单添加的参考图
    //   是以芯片形式插入在提示词编辑器内部的；若先挂图再「全选 + 插入文本」填提示词，会把图片芯片一起覆盖掉，
    //   导致生成时没有带图。旧版界面的图片在独立的素材栏中，先填文本后挂图同样不受影响。

    // 3. 定位 ProseMirror 输入框
    let editor = document.querySelector("flow-rich-text-editor div.ProseMirror") || 
                 document.querySelector("div.ProseMirror[contenteditable='true']");
    if (!editor) {
      for (let i = 0; i < 10; i++) {
        await delay(300);
        editor = document.querySelector("flow-rich-text-editor div.ProseMirror") || 
                 document.querySelector("div.ProseMirror[contenteditable='true']");
        if (editor) break;
      }
    }

    if (!editor) {
      throw new Error("页面上未找到提示词输入框 (flow-rich-text-editor ProseMirror)");
    }

    // 4. 拼装拼接后的提示词
    const finalPrompt = `${presetBefore || ""}
${lineText || ""}
${presetAfter || ""}`.trim();
    params.finalPrompt = finalPrompt;
    console.log(`[FlowUI] 正在填入提示词 (第 ${rowIndex + 1} 个任务, 子行 ${lineIndex + 1}): "${finalPrompt.substring(0, 60)}..."`);

    // 5. 注入文本到 ProseMirror 编辑器 (支持多行段落，先确保残留文本被清空，再注入新文本)
    try {
      editor.focus();
    } catch (e) {}

    // 若编辑器内仍有任何残留文本，先用 ProseMirror 事务清空
    if ((editor.textContent || "").trim().length > 0 && editor.pmViewDesc && editor.pmViewDesc.view) {
      try {
        const view = editor.pmViewDesc.view;
        view.dispatch(view.state.tr.delete(0, view.state.doc.content.size));
      } catch (_) {}
    }

    let textInjected = false;

    // 策略 A: ProseMirror View 原生多行段落事务注入
    if (editor.pmViewDesc && editor.pmViewDesc.view) {
      try {
        const view = editor.pmViewDesc.view;
        const schema = view.state.schema;
        const lines = finalPrompt.split("\n");
        const pType = schema.nodes.paragraph;
        const paragraphs = lines.map(line => {
          return line ? pType.create(null, schema.text(line)) : pType.create();
        });
        const docNode = schema.nodes.doc.create(null, paragraphs);
        const tr = view.state.tr.replaceWith(0, view.state.doc.content.size, docNode.content);
        view.dispatch(tr);
        textInjected = true;
        console.log("[FlowUI] 已通过 ProseMirror EditorView.dispatch 原生注入多行段落文本");
      } catch (pmErr) {
        console.warn("[FlowUI] ProseMirror View dispatch 异常，转入 DOM 注入:", pmErr);
      }
    }

    // 策略 B: DOM 原生选中与 execCommand
    if (!textInjected) {
      try {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(editor);
        sel.removeAllRanges();
        sel.addRange(range);
        textInjected = document.execCommand("insertText", false, finalPrompt);
      } catch (domErr) {
        console.warn("[FlowUI] execCommand 注入失败:", domErr);
      }
    }

    // 策略 C: 结构化段落替换（严格比对去空白后的文本，防止旧提示词未被替换或拼接残留）
    const normEditorText = (editor.textContent || "").replace(/\s+/g, "");
    const normFinalPrompt = finalPrompt.replace(/\s+/g, "");
    if (!textInjected || normEditorText !== normFinalPrompt) {
      console.log("[FlowUI] 检测到编辑器文本与目标提示词不一致，执行强制段落覆盖替换...");
      if (typeof editor.replaceChildren === "function") {
        const paragraphs = finalPrompt.split("\n").map(l => {
          const p = document.createElement("p");
          p.textContent = l || "";
          return p;
        });
        editor.replaceChildren(...paragraphs);
      } else if (typeof editor.appendChild === "function") {
        setSafeHTML(editor, "");
        const lines = finalPrompt.split("\n");
        lines.forEach(l => {
          const p = document.createElement("p");
          p.textContent = l || "";
          editor.appendChild(p);
        });
      } else {
        editor.textContent = finalPrompt;
      }
    }

    // 派发全面的事件确保 Angular 表单状态更新为最新提示词
    editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertFromPaste", data: finalPrompt }));
    editor.dispatchEvent(new Event("input", { bubbles: true }));
    editor.dispatchEvent(new Event("change", { bubbles: true }));
    window.promptBoxStore?.getState?.().actions?.setText?.(finalPrompt);
    window.promptBoxStore?.getState?.().actions?.setPrompt?.(finalPrompt);
    await delay(300);

    // 5.5 填好提示词后再挂载参考图片数组（素材模式）或 首帧/尾帧素材
    if (useMultiRefFlow) {
      placeCaretAtEditorEnd(editor);
      await attachReferenceImagesToPage(refImgList);
      await delay(300);
      ensurePromptTextPresent(editor, finalPrompt);
    } else if (hasImageToAttach) {
      placeCaretAtEditorEnd(editor);
      try {
        await attachImageToPage(image, targetFootage, "start");
      } catch (imgErr) {
        if (imgErr && imgErr.imageSelectionError) throw imgErr;
        console.warn("[FlowUI] 注入首帧/参考图片原料异常 (继续执行):", imgErr);
      }
      await delay(300);
      ensurePromptTextPresent(editor, finalPrompt);
    }

    if (hasEndImageToAttach) {
      await cleanupPageOverlays();
      try {
        await attachImageToPage(endImage, targetFootage, "end");
      } catch (endErr) {
        if (endErr && endErr.imageSelectionError) throw endErr;
        console.warn("[FlowUI] 注入尾帧图片原料异常 (继续执行):", endErr);
      }
      await delay(300);
      ensurePromptTextPresent(editor, finalPrompt);
    }

    // 5.6 素材模式下先添加图片，再添加「语音 (Voice)」原料（支持 Veo 3.1 / Veo 3.1 Lite / Lower Priority / Omni 1.2）
    if (targetVoiceName && targetFootage === "VIDEO_REFERENCES" && !hasEndImageToAttach) {
      await cleanupPageOverlays();
      placeCaretAtEditorEnd(editor);
      await attachVoiceToPage(targetVoiceName, targetVoiceStyle);
      await delay(300);
      ensurePromptTextPresent(editor, finalPrompt);
    }

    // 6. 提交前首帧 / 多参考图与尾帧挂载状态二次复核与补救
    if (useMultiRefFlow) {
      let curCnt = countAttachedReferenceChips();
      if (curCnt < refImgList.length) {
        console.warn(`[FlowUI] ⚠️ 多参考图期望 ${refImgList.length} 张，当前已挂载 ${curCnt} 张，等待复检...`);
        await delay(400);
        curCnt = countAttachedReferenceChips();
      }
      if (curCnt === 0) {
        const err = new Error(`Flow 素材模式未能挂载任何参考图（要求 ${refImgList.length} 张），已阻止提交`);
        err.imageSelectionError = true;
        throw err;
      }
      console.log(`[FlowUI] ✅ 提交前素材模式参考图校验: ${curCnt}/${refImgList.length} 张`);
    } else if (hasImageToAttach) {
      let isMounted = verifyImageAttached(image, targetFootage, "start");
      if (!isMounted) {
        console.warn(`[FlowUI] ⚠️ 提交前首次检查发现首帧素材 [${image.displayName || "图片"}] 尚未挂载，等待后复检...`);
        await delay(400);
        isMounted = verifyImageAttached(image, targetFootage, "start");
      }
      if (!isMounted) {
        console.warn(`[FlowUI] ⚠️ 正在执行二次挂载首帧素材重试...`);
        placeCaretAtEditorEnd(editor);
        await attachImageToPage(image, targetFootage, "start");
        await delay(600);
        ensurePromptTextPresent(editor, finalPrompt);
        isMounted = verifyImageAttached(image, targetFootage, "start");
      }
      if (isMounted) {
        console.log(`[FlowUI] ✅ 提交前首帧挂载校验通过: [${image.displayName || "素材图片"}] 已正确挂载！`);
      } else {
        console.warn(`[FlowUI] ⚠️ 首帧挂载检测未直接捕获到芯片，继续执行...`);
      }
    }

    if (hasEndImageToAttach) {
      let isEndMounted = verifyImageAttached(endImage, targetFootage, "end");
      if (!isEndMounted) {
        console.warn(`[FlowUI] ⚠️ 提交前首次检查发现尾帧素材 [${endImage.displayName || "尾帧图片"}] 尚未挂载，等待后复检...`);
        await delay(400);
        isEndMounted = verifyImageAttached(endImage, targetFootage, "end");
      }
      if (!isEndMounted) {
        console.warn(`[FlowUI] ⚠️ 正在执行二次挂载尾帧素材重试...`);
        await cleanupPageOverlays();
        await attachImageToPage(endImage, targetFootage, "end");
        await delay(600);
        ensurePromptTextPresent(editor, finalPrompt);
        isEndMounted = verifyImageAttached(endImage, targetFootage, "end");
      }
      if (isEndMounted) {
        console.log(`[FlowUI] ✅ 提交前尾帧挂载校验通过: [${endImage.displayName || "尾帧图片"}] 已正确挂载到结束帧槽位！`);
      } else {
        const err = new Error(`尾帧图片「${endImage.displayName || getFilenameFromPath(endImage.localImagePath || "") || "尾帧"}」未能挂载到 Flow 结束帧槽位，已中止提交以避免消耗积分生成错误视频`);
        err.imageSelectionError = true;
        throw err;
      }
    }

    // 7. 查找生成按钮 (button.generate-icon-button / <mat-icon>arrow_forward</mat-icon>) 并确保可点击发送
    const isBtnReady = (b) => b && !b.disabled && !b.hasAttribute("disabled") && b.getAttribute("aria-disabled") !== "true" && !b.classList.contains("mat-mdc-button-disabled") && !b.classList.contains("flow-icon-button-disabled");
    const checkObservedCreditsShortfall = () => {
      const info = lastObservedFlowPanelInfo;
      if (!info || info.creditCost == null || info.creditCost <= 0 || (Date.now() - (info.ts || 0)) > 120000) return "";
      const livePts = (typeof window.__flowCueGetCachedPoints === "function") ? window.__flowCueGetCachedPoints() : null;
      if (livePts !== null && Number.isFinite(livePts) && livePts < info.creditCost) {
        const tierHint = info.hasDurationControl === false ? `普通版 ${info.modelText || "Veo 3.1 - Lite"} 固定 ${info.fixedDurationSec || 8} 秒需消耗 ${info.creditCost} 积分` : `本次生成需消耗 ${info.creditCost} 积分`;
        return `当前账号余额仅 ${livePts} 积分，不足 ${tierHint}`;
      }
      return "";
    };
    let button;
    let durationResynced = false;
    let editorRewoken = false;
    for (let i = 0; i < 40; i++) {
      if (isStopRequested) throw new Error("用户已停止任务");
      button = findFlowGenerateButton();
      if (isBtnReady(button)) break;
      if (i >= 3) {
        const shortfall = checkObservedCreditsShortfall();
        if (shortfall) {
          throw new Error(shortfall);
        }
        if (detectInsufficientCreditsWarning()) {
          const costSuffix = lastObservedFlowPanelInfo?.creditCost ? `（当前模型需 ${lastObservedFlowPanelInfo.creditCost} 积分）` : "";
          throw new Error(`当前账号积分不足以生成 ${duration || "目标"} 秒视频${costSuffix}`);
        }
      }
      if (i === 4 && button && !isBtnReady(button) && !editorRewoken && finalPrompt) {
        editorRewoken = true;
        // 若 Angular 表单未感知到 DOM 写入（例如切换模型后编辑器失焦），温和唤醒 ProseMirror 触发校验
        try {
          const curEd = document.querySelector("flow-rich-text-editor div.ProseMirror") || editor;
          if (curEd) {
            curEd.focus();
            if (curEd.pmViewDesc && curEd.pmViewDesc.view) {
              const v = curEd.pmViewDesc.view;
              const curTxt = String(curEd.textContent || "").trim();
              if (!curTxt) {
                v.dispatch(v.state.tr.insertText(finalPrompt));
              } else {
                v.dispatch(v.state.tr.insertText(" ", v.state.doc.content.size));
                v.dispatch(v.state.tr.delete(v.state.doc.content.size - 1, v.state.doc.content.size));
              }
            } else {
              placeCaretAtEditorEnd(curEd);
              try {
                document.execCommand("insertText", false, " ");
                document.execCommand("delete", false, null);
              } catch (_) {}
            }
            curEd.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: finalPrompt }));
            curEd.dispatchEvent(new Event("input", { bubbles: true }));
            curEd.dispatchEvent(new Event("change", { bubbles: true }));
          }
        } catch (_) {}
      }
      const isFixedNoDurModel = lastObservedFlowPanelInfo && lastObservedFlowPanelInfo.hasDurationControl === false && (Date.now() - (lastObservedFlowPanelInfo.ts || 0)) < 60000;
      if (i === 6 && (!button || !isBtnReady(button)) && duration != null && !durationResynced && !isFixedNoDurModel) {
        durationResynced = true;
        console.warn(`[FlowUI] ⚠️ 生成按钮暂不可用（可能存在积分不足叹号或时长被重置），自动重新同步目标时长 ${duration} 秒...`);
        try {
          await syncPageVideoSettings({
            resolution: targetRes,
            aspectRatio: targetAspect,
            videoModel: targetModel,
            footageType: targetFootage,
            count: targetCount,
            duration: duration
          });
          await cleanupPageOverlays();
          await delay(400);
        } catch (resyncErr) {
          if (resyncErr && resyncErr.configurationError) throw resyncErr;
          console.warn("[FlowUI] 重新同步时长异常:", resyncErr);
        }
        button = findFlowGenerateButton();
        if (isBtnReady(button)) break;
      }
      // 若按钮仍 disabled，尝试重新派发输入事件激活
      if (button && !isBtnReady(button)) {
        editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: finalPrompt }));
        editor.dispatchEvent(new Event("input", { bubbles: true }));
        editor.dispatchEvent(new Event("change", { bubbles: true }));
      }
      button = null;
      await delay(500);
    }
    if (!button) {
      button = findFlowGenerateButton();
      const shortfallFinal = checkObservedCreditsShortfall();
      if (shortfallFinal) {
        throw new Error(shortfallFinal);
      }
      if (!button) {
        if (detectInsufficientCreditsWarning()) {
          throw new Error(`当前账号积分不足以生成 ${duration || "目标"} 秒视频（已确认时长设置，页面仍提示积分不足）`);
        }
        throw new Error("Flow 生成按钮尚未就绪，请检查页面提示");
      }
      if (!isBtnReady(button) && detectInsufficientCreditsWarning()) {
        throw new Error(`当前账号积分不足以生成 ${duration || "目标"} 秒视频（生成按钮已被页面锁定）`);
      }
      console.warn("[FlowUI] ⚠️ 生成按钮超时未就绪，强制解除 disabled 限制触发点击");
      button.removeAttribute("disabled");
      button.disabled = false;
      button.setAttribute("aria-disabled", "false");
      button.classList.remove("mat-mdc-button-disabled", "flow-icon-button-disabled");
    }

    await sendToExtension("setActiveTask", {
      download_path: resolveDownloadPath(params.download_path, params),
      rowIndex, lineIndex, projectId: getStorageKey()
    });
    if (isStopRequested) throw new Error("用户已停止任务");
    params.submissionId = crypto.randomUUID();
    const task = state.tasks[rowIndex];
    task.taskId = task.taskId || crypto.randomUUID();
    task.mediaBindings = task.mediaBindings || [];
    task.downloadIds = task.downloadIds || [];
    task.downloadIds[lineIndex] = null;
    task.videoUrls = task.videoUrls || [];
    task.videoUrls[lineIndex] = null;
    task.mediaBindings[lineIndex] = {
      schema: 2, submissionId: params.submissionId, taskId: task.taskId,
      mediaIds: [], readyIds: [], downloadPath: resolveDownloadPath(params.download_path, params)
    };

    await saveState();
    if (isStopRequested) throw new Error("用户已停止任务");
    snapshotCurrentDomMedia();
    window.currentProcess = params;
    state.activeTasksQueue = [params];

    // 重新获取最新 DOM 引用，防止异步等待期间按钮被 Angular 重绘替换
    const dismissBlockingBackdrops = () => {
      try {
        const bds = document.querySelectorAll(".cdk-overlay-backdrop");
        if (bds.length > 0) {
          document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
          bds.forEach(bd => { try { bd.click(); } catch (_) {} });
        }
      } catch (_) {}
    };
    const describeEl = (el) => {
      if (!el) return "null";
      const tag = (el.tagName || "").toLowerCase();
      const cls = String(el.className || "").trim().split(/\s+/).filter(Boolean).slice(0, 3).join(".");
      const aria = el.getAttribute?.("aria-label") || "";
      return `${tag}${cls ? "." + cls : ""}${aria ? `[aria=${aria}]` : ""}`;
    };
    const withFlowPanelPassThrough = async (fn) => {
      const panels = [
        document.getElementById("flow-batch-root"),
        document.getElementById("flow-batch-overlay"),
        document.getElementById("flow-batch-fab-container"),
      ].filter(Boolean);
      const prev = panels.map(p => ({ el: p, pe: p.style?.pointerEvents || "" }));
      try {
        for (const item of prev) {
          if (item.el.style) item.el.style.pointerEvents = "none";
        }
        return await fn();
      } finally {
        for (const item of prev) {
          try { if (item.el.style) item.el.style.pointerEvents = item.pe; } catch (_) {}
        }
      }
    };
    const getCurEditor = () =>
      document.querySelector("flow-rich-text-editor div.ProseMirror") ||
      document.querySelector("div.ProseMirror[contenteditable='true']");
    const isSubmissionAccepted = () => {
      const boundIdsNow = task.mediaBindings?.[lineIndex]?.mediaIds || [];
      if (params.generateRequestSent || boundIdsNow.length > 0 || isFlowCurrentlyGenerating()) return true;
      const curEd = getCurEditor();
      if (curEd && finalPrompt && !(curEd.textContent || "").trim()) return true;
      return false;
    };
    const waitForSubmissionAccepted = async (maxMs) => {
      const startTs = Date.now();
      while (Date.now() - startTs < maxMs) {
        if (isStopRequested) throw new Error("用户已停止任务");
        if (isSubmissionAccepted()) return true;
        await delay(150);
      }
      return isSubmissionAccepted();
    };
    const getButtonCenter = (btn) => {
      const rect = btn?.getBoundingClientRect?.();
      if (rect && rect.width > 0 && rect.height > 0) {
        return { cx: Math.round(rect.left + rect.width / 2), cy: Math.round(rect.top + rect.height / 2), rect };
      }
      const ic = btn?.querySelector?.("mat-icon, .google-symbols");
      const r2 = ic?.getBoundingClientRect?.();
      if (r2 && r2.width > 0 && r2.height > 0) {
        return { cx: Math.round(r2.left + r2.width / 2), cy: Math.round(r2.top + r2.height / 2), rect: r2 };
      }
      return { cx: 0, cy: 0, rect: null };
    };

    dismissBlockingBackdrops();
    button = findFlowGenerateButton() || button;
    try { button.scrollIntoView?.({ block: "center", inline: "nearest" }); } catch (_) {}
    const arrowIcon = Array.from(button.querySelectorAll("mat-icon, .google-symbols")).find(ic => (ic.textContent || "").trim() === "arrow_forward") || button.querySelector("mat-icon");
    const clickEl = arrowIcon || button;
    const { cx, cy } = getButtonCenter(button);
    const topEl = (cx > 0 && cy > 0 && typeof document.elementFromPoint === "function") ? document.elementFromPoint(cx, cy) : null;
    const btnDesc = describeEl(button);
    const topDesc = describeEl(topEl);
    const curEd0 = getCurEditor();
    const editorLen = (curEd0?.textContent || "").trim().length;

    console.log(`[FlowUI] 🚀 触发生成按钮发送 (模型=${targetModel}, 按钮=${btnDesc}, 坐标=(${cx},${cy}), 顶层元素=${topDesc}, 提示词=${editorLen}字)`);
    try {
      if (typeof button.focus === "function") button.focus();
      if (typeof PointerEvent !== "undefined") {
        clickEl.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 1 }));
        clickEl.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, pointerId: 1, isPrimary: true, button: 0, buttons: 0 }));
      }
      clickEl.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
      clickEl.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 0 }));
    } catch (_) {}
    button.click();

    let accepted = await waitForSubmissionAccepted(1800);

    // 阶段 2 兜底：若首次合成 DOM 点击 1.8s 后未触发任何生成请求（常见于 Flow 校验 isTrusted / 窗口未聚焦 / 悬浮层遮挡），升级为 CDP 硬件级真实点击 (isTrusted=true)
    if (!accepted) {
      dismissBlockingBackdrops();
      const curEditor = getCurEditor();
      const editorHasText = curEditor && (curEditor.textContent || "").trim().length > 0;
      const curBtn = findFlowGenerateButton();
      if (editorHasText && curBtn && isBtnReady(curBtn)) {
        try { curBtn.scrollIntoView?.({ block: "center", inline: "nearest" }); } catch (_) {}
        await delay(100);
        const pt2 = getButtonCenter(curBtn);
        if (typeof sendToExtension === "function" && pt2.cx > 0 && pt2.cy > 0) {
          console.log(`[FlowUI] 🔁 首次 DOM 点击 1.8s 后未检测到生成请求，升级为 CDP 硬件级真实点击 (isTrusted=true) @(${pt2.cx}, ${pt2.cy})...`);
          let ncRes = null;
          try {
            ncRes = await withFlowPanelPassThrough(() => sendToExtension("nativeClick", { x: pt2.cx, y: pt2.cy }));
          } catch (ncErr) {
            console.warn("[FlowUI] CDP 硬件点击发送按钮异常:", ncErr);
          }
          if (!ncRes || ncRes.ok === false) {
            console.warn("[FlowUI] ⚠️ CDP 硬件点击返回未成功，补充触发 DOM click:", ncRes?.error || "unknown");
            curBtn.click();
          }
        } else {
          console.log("[FlowUI] 🔁 首次点击 1.8s 后未检测到生成网络请求，执行单次兜底点击...");
          curBtn.click();
        }
        accepted = await waitForSubmissionAccepted(2400);
      }
    }

    // 阶段 3 兜底：若硬件点击仍未触发生成且提示词仍留在框内，聚焦 ProseMirror 发送原生 Enter（或 form.requestSubmit）
    if (!accepted) {
      const curEditor = getCurEditor();
      const editorHasText = curEditor && (curEditor.textContent || "").trim().length > 0;
      const curBtn = findFlowGenerateButton();
      if (editorHasText && curEditor && (!curBtn || isBtnReady(curBtn))) {
        console.log("[FlowUI] 🔁 硬件点击后仍未检测到生成请求，聚焦提示词框并尝试原生 Enter 提交...");
        placeCaretAtEditorEnd(curEditor);
        let keyOk = false;
        if (typeof sendToExtension === "function") {
          try {
            const kr = await sendToExtension("nativeKeyPress", { key: "Enter" });
            keyOk = !!(kr && kr.ok);
          } catch (kErr) {
            console.warn("[FlowUI] CDP 原生 Enter 发送异常:", kErr);
          }
        }
        if (!keyOk) {
          curEditor.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
          curEditor.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true }));
          const parentForm = curBtn?.closest?.("form") || curEditor.closest?.("form");
          if (parentForm && typeof parentForm.requestSubmit === "function") {
            try { parentForm.requestSubmit(curBtn || undefined); } catch (_) {}
          }
        }
        accepted = await waitForSubmissionAccepted(2400);
      }
    }

    if (!accepted) {
      if (detectInsufficientCreditsWarning()) {
        throw new Error(`当前账号积分不足以生成 ${duration || "目标"} 秒视频（提交被 Flow 拦截）`);
      }
      const curEditor = getCurEditor();
      const stillHasText = !!(curEditor && (curEditor.textContent || "").trim().length > 0);
      const curBtn = findFlowGenerateButton();
      if (stillHasText && curBtn && isBtnReady(curBtn) && !isFlowCurrentlyGenerating()) {
        const pt3 = getButtonCenter(curBtn);
        const top3 = (pt3.cx > 0 && pt3.cy > 0 && typeof document.elementFromPoint === "function") ? describeEl(document.elementFromPoint(pt3.cx, pt3.cy)) : "unknown";
        throw new Error(`点击发送按钮后未触发 Flow 生成请求（模型=${targetModel}，按钮=${describeEl(curBtn)}，顶层元素=${top3}，已依次尝试 DOM/硬件点击/Enter）`);
      }
    }
  }

  function getProjectTiles() {
    return Array.from(document.querySelectorAll("flow-grid-tile-container:has(flow-video-tile video)"));
  }

  function isFlowCurrentlyGenerating() {
    return !!document.querySelector("flow-generate-icon-button mat-spinner, flow-generate-icon-button .mat-mdc-progress-spinner");
  }


  function resolveDownloadPath(downloadPath, processInfo = {}) {
    // 统一约定：
    //   - 合拍任务（以 "合拍/" 开头）：直接保留「浏览器默认下载路径/合拍/<YYYY-MM-DD>/<文件名>.mp4」结构，不套 Flow/ 或逐任务子夹
    //   - 常规 Flow 任务：落入「浏览器默认下载路径/Flow/<任务名>/<文件名>.mp4」
    const fallbackProject = sanitizePathName(
      processInfo?.projectName || processInfo?.project_name || getProjectName() || "Default"
    ) || "Default";
    const wrapperDirNames = new Set(["flow", "flowcue_story", "runninghub-minimax-h3"]);

    if (typeof downloadPath === "string" && downloadPath.trim()) {
      const normalized = downloadPath.trim().replace(/\\/g, "/");
      const parts = normalized.replace(/^[a-zA-Z]:\//, "").replace(/^\/+/, "").split("/").filter(Boolean);
      const duetRootIdx = parts.findIndex(p => p === "合拍");
      if (duetRootIdx >= 0 && duetRootIdx < parts.length - 1) {
        const duetSegs = parts.slice(duetRootIdx).filter(p => p !== "." && p !== "..");
        let rawFn = duetSegs.pop() || "";
        let fn = sanitizePathName(rawFn);
        if (!fn) {
          const baseName = sanitizePathName((processInfo.image?.displayName || `task_${(processInfo.rowIndex || 0) + 1}`).replace(/\.\w*$/, "")) || "video";
          fn = `${baseName}.mp4`;
        } else if (!/\.mp4$/i.test(fn)) {
          fn = `${fn}.mp4`;
        }
        const safeDirs = duetSegs.map(s => sanitizePathName(s)).filter(Boolean);
        if (safeDirs.length === 0) safeDirs.push("合拍");
        return `${safeDirs.join("/")}/${fn}`;
      }
      let rawFilename = parts.length > 0 ? parts.pop() : "";
      let filename = sanitizePathName(rawFilename);
      if (!filename) {
        const baseName = sanitizePathName((processInfo.image?.displayName || `task_${(processInfo.rowIndex || 0) + 1}`).replace(/\.\w*$/, "")) || "video";
        filename = `${baseName}-${(processInfo.lineIndex || 0) + 1}.mp4`;
      } else if (!/\.mp4$/i.test(filename)) {
        filename = `${filename}.mp4`;
      }

      let folder = "";
      const downloadsIndex = parts.findIndex(p => p.toLowerCase() === "downloads");
      if (downloadsIndex > 0) {
        folder = parts[downloadsIndex - 1];
      } else if (parts.length >= 2 && parts[parts.length - 1].toLowerCase() === "videos") {
        folder = parts[parts.length - 2];
      } else if (parts.length >= 1) {
        const tail = parts[parts.length - 1];
        if (!wrapperDirNames.has(tail.toLowerCase())) {
          folder = tail;
        }
      }

      const safeFolder = sanitizePathName(folder) || fallbackProject;
      return `Flow/${safeFolder}/${filename}`;
    }
    const name = sanitizePathName((processInfo.image?.displayName || `task_${(processInfo.rowIndex || 0) + 1}`).replace(/\.\w*$/, "")) || "video";
    return `Flow/${fallbackProject}/${name}-${(processInfo.lineIndex || 0) + 1}.mp4`;
  }

  function isStaticShowcaseAsset(url) {
    return !url || /\/website\/flow\/|\/flow_camera\/|\/showcase\/|gstatic\.com|recaptcha|(?:left|right|center|high)\.mp4/i.test(url);
  }

  // 校验 Flow CDN 视频 URL 是否携带完整签名参数 (防止被 \\u003d 截断导致下载成 .xml 报错)
  function isValidFlowVideoUrl(value) {
    if (!value || typeof value !== "string") return false;
    const clean = value.trim().replace(/&amp;/g, "&");
    try {
      const u = new URL(clean);
      if (u.hostname === "flow-content.google") {
        if (!/^\/video\/[a-zA-Z0-9_-]+$/.test(u.pathname)) return false;
        const exp = u.searchParams.get("Expires");
        const sig = u.searchParams.get("Signature");
        return !!(exp && /^\d+$/.test(exp) && sig && sig.length >= 8);
      }
      if (u.hostname === "flow.google.com" && u.pathname.startsWith("/asb/")) return true;
      if (u.hostname === "labs.google" && u.pathname === "/fx/api/trpc/media.getMediaUrlRedirect") return true;
    } catch (_) {}
    return false;
  }

  function videoIdentity(url) {
    try {
      const parsed = new URL(url);
      if (parsed.hostname === "flow-content.google" && parsed.pathname.startsWith("/video/")) return parsed.origin + parsed.pathname;
      if (parsed.hostname === "flow.google.com" && parsed.pathname.startsWith("/asb/")) return parsed.origin + parsed.pathname;
    } catch (_) {}
    return url;
  }

  function mediaIdFromVideoUrl(value) {
    try {
      const url = new URL(value);
      if (url.hostname === "flow-content.google") return url.pathname.match(/^\/video\/([a-zA-Z0-9_-]+)$/)?.[1] || null;
      if (url.hostname === "flow.google.com" && url.pathname.startsWith("/asb/")) {
        return url.pathname.match(/^\/asb\/([a-zA-Z0-9_-]+)/)?.[1] || null;
      }
      if (url.hostname === "labs.google" && url.pathname === "/fx/api/trpc/media.getMediaUrlRedirect") {
        const name = url.searchParams.get("name") || "";
        return name.match(/(?:^|\/)media\/([a-zA-Z0-9_-]+)$/)?.[1] || (/^[a-zA-Z0-9_-]+$/.test(name) ? name : null);
      }
    } catch (_) {}
    return null;
  }

  // 从视频缩略图 <img class="thumbnail" alt="生成的视频缩略图" src="https://flow-content.google/image/<uuid>?..."> 或 /asb/<token> 提取视频 ID
  function mediaIdFromImageThumbnailUrl(value) {
    if (!value || typeof value !== "string") return null;
    try {
      const url = new URL(value.trim().replace(/&amp;/g, "&"));
      if (url.hostname === "flow-content.google") {
        return url.pathname.match(/^\/image\/([a-zA-Z0-9_-]+)$/)?.[1] || null;
      }
      if (url.hostname === "flow.google.com" && url.pathname.startsWith("/asb/")) {
        return url.pathname.match(/^\/asb\/([a-zA-Z0-9_-]+)/)?.[1] || null;
      }
    } catch (_) {}
    return null;
  }

  function queryVideoTileElements(root = document) {
    if (!root || typeof root.querySelectorAll !== "function") return [];
    const tiles = new Set(root.querySelectorAll("flow-video-tile"));
    root.querySelectorAll("flow-grid-tile-container").forEach(el => {
      if (!el.querySelector("flow-image-tile")) tiles.add(el);
    });
    return Array.from(tiles);
  }

  function isVideoThumbnailImg(imgEl) {
    if (!imgEl || imgEl.tagName !== "IMG") return false;
    if (typeof imgEl.closest === "function" && imgEl.closest("flow-image-tile")) return false;
    const alt = (imgEl.getAttribute("alt") || "").trim();
    const cls = (imgEl.className || "").toString();
    if (/视频缩略图|影片縮圖|video\s*thumbnail/i.test(alt)) return true;
    if (cls.includes("thumbnail") && typeof imgEl.closest === "function") {
      if (imgEl.closest("flow-video-tile")) return true;
      const gridC = imgEl.closest("flow-grid-tile-container");
      if (gridC && !gridC.querySelector("flow-image-tile")) return true;
    }
    return false;
  }

  // 在每次提交前拍摄当前页面所有已存在的 <video> 与视频缩略图 <img> 快照，防止把旧视频误判为新生成视频
  function snapshotCurrentDomMedia() {
    document.querySelectorAll("video").forEach(v => {
      const src = (v.getAttribute("src") || v.currentSrc || v.src || "").trim().replace(/&amp;/g, "&");
      if (src) {
        markDownloadedUrl(src);
        const vId = mediaIdFromVideoUrl(src);
        if (vId) {
          markDownloadedUrl(`https://flow-content.google/video/${vId}`);
          markDownloadedUrl(`https://flow.google.com/asb/${vId}`);
        }
      }
    });
    document.querySelectorAll("flow-video-tile img, img.thumbnail, img[src*='flow-content.google/image/'], img[src*='flow.google.com/asb/']").forEach(img => {
      if (isVideoThumbnailImg(img)) {
        const src = (img.getAttribute("src") || img.src || "").trim().replace(/&amp;/g, "&");
        if (src) markDownloadedUrl(src);
        const mId = mediaIdFromImageThumbnailUrl(src);
        if (mId) {
          markDownloadedUrl(`https://flow-content.google/video/${mId}`);
          markDownloadedUrl(`https://flow.google.com/asb/${mId}`);
        }
      }
    });
  }

  function wasVideoSeen(url, videoEl = null) {
    const identity = videoIdentity(url);
    if (seenVideoIdentitySet.has(identity) || downloadedUrlsSet.has(url)) return true;
    const mId = mediaIdFromVideoUrl(url);
    if (mId) {
      const bound = findMediaBinding(mId);
      if (bound && (bound.rowIndex !== state.currentIndex || bound.lineIndex !== state.currentLineIndex || bound.task?.downloaded?.[bound.lineIndex])) {
        return true;
      }
    }
    // 针对 /asb/ 缩略图与视频 ID 不同的情况：检查该 <video> 所属 flow-video-tile 的缩略图是否已在旧快照集合中
    const el = videoEl || Array.from(document.querySelectorAll("flow-video-tile video, flow-grid-tile-container video, video")).find(v => {
      const vSrc = (v.getAttribute("src") || v.currentSrc || v.src || "").trim().replace(/&amp;/g, "&");
      return vSrc && videoIdentity(vSrc) === identity;
    });
    if (el && typeof el.closest === "function") {
      const tile = el.closest("flow-video-tile") || el.closest("flow-grid-tile-container");
      if (tile) {
        const thumbImg = tile.querySelector("img.thumbnail, img[src*='flow.google.com/asb/'], img[src*='flow-content.google/image/']");
        const thumbSrc = thumbImg ? (thumbImg.getAttribute("src") || thumbImg.src || "").trim().replace(/&amp;/g, "&") : "";
        if (thumbSrc && (seenVideoIdentitySet.has(videoIdentity(thumbSrc)) || downloadedUrlsSet.has(thumbSrc))) {
          return true;
        }
      }
    }
    return false;
  }

  function findMediaBinding(mediaId) {
    if (!mediaId) return null;
    for (let rowIndex = 0; rowIndex < state.tasks.length; rowIndex++) {
      const task = state.tasks[rowIndex];
      for (let lineIndex = 0; lineIndex < (task.mediaBindings || []).length; lineIndex++) {
        const binding = task.mediaBindings[lineIndex];
        if (binding?.schema === 2 && binding.mediaIds.includes(mediaId)) return { task, binding, rowIndex, lineIndex };
      }
    }
    return null;
  }

  // 定位属于当前任务行的批次容器 (基于 mediaId 强绑定与行独占提示词特征匹配，避免预设模板词误匹配旧容器)
  function findCurrentBatchContainer(activeTask, lineIndex) {
    const activeProcess = window.currentProcess;
    const binding = activeTask?.mediaBindings?.[lineIndex];
    const boundIds = binding?.mediaIds || [];
    const containers = Array.from(document.querySelectorAll(".batch-container, .virtual-item-container"));
    if (!containers.length) return null;

    // 优先策略 1: 如果容器内的 video 或视频缩略图 img 包含当前任务绑定的 mediaId，100% 确认为本任务容器！
    if (boundIds.length > 0) {
      for (const container of containers) {
        const videos = Array.from(container.querySelectorAll("video"));
        for (const v of videos) {
          const src = (typeof v.getAttribute === "function" ? v.getAttribute("src") : null) || v.currentSrc || v.src;
          const vId = mediaIdFromVideoUrl(src);
          if (vId && boundIds.includes(vId)) {
            console.log(`[FlowUI] 🎯 [findCurrentBatchContainer] 根据 video mediaId (${vId}) 精准锁定当前任务批次容器`);
            return container;
          }
        }
        const thumbs = Array.from(container.querySelectorAll("img.thumbnail, img[src*='flow-content.google/image/'], img[src*='flow.google.com/asb/']"));
        for (const img of thumbs) {
          const imgId = mediaIdFromImageThumbnailUrl(img.getAttribute("src") || img.src);
          if (imgId && boundIds.includes(imgId)) {
            console.log(`[FlowUI] 🎯 [findCurrentBatchContainer] 根据缩略图 mediaId (${imgId}) 精准锁定当前任务批次容器`);
            return container;
          }
        }
      }
    }

    // 优先策略 2: 使用当前行独有的 lineText (而非包含公共预设模板的 finalPrompt) 进行精准比对
    const uniqueLineText = (activeProcess?.lineText || activeTask?.lines?.[lineIndex] || "").trim();
    if (uniqueLineText) {
      const cleanLine = uniqueLineText.replace(/\s+/g, "");
      if (cleanLine.length >= 4) {
        for (const container of containers) {
          const promptEl = container.querySelector(".prompt-text, flow-expandable-prompt");
          const domText = (promptEl ? (promptEl.innerText || promptEl.textContent || "") : "").replace(/\s+/g, "");
          if (domText && domText.includes(cleanLine)) {
            console.log("[FlowUI] 🎯 [findCurrentBatchContainer] 根据当前行独占文案特征精准锁定当前任务批次容器");
            return container;
          }
        }
      }
    }

    // 严禁盲目返回 containers[0]，若当前任务的新批次尚未生成，必须返回 null 继续等待！
    return null;
  }

  async function triggerDownloadFromNewestTile() {
    console.log("[FlowUI] 🔍 triggerDownloadFromNewestTile 开始扫描当前任务批次 video 元素...");
    const activeTask = state.tasks[state.currentIndex];
    const targetBatchContainer = findCurrentBatchContainer(activeTask, state.currentLineIndex);

    const targetTiles = targetBatchContainer ? 
      Array.from(targetBatchContainer.querySelectorAll("flow-video-tile")) : 
      Array.from(document.querySelectorAll("flow-video-tile"));
    if (targetTiles.length > 0) {
      triggerTileHover(targetTiles[0]);
      await delay(300);
    }
    const videoList = targetBatchContainer ? 
      Array.from(targetBatchContainer.querySelectorAll("video")) : 
      Array.from(document.querySelectorAll("flow-video-tile video, video"));
    console.log(`[FlowUI] triggerDownloadFromNewestTile 找到 ${videoList.length} 个 video 元素`);
    for (const video of videoList) {
      const src = (typeof video.getAttribute === "function" ? video.getAttribute("src") : null) || video.currentSrc || video.src;
      console.log(`[FlowUI] 尝试对 video 触发下载: src=${(src || '').substring(0, 80)}`);
      if (src && isValidFlowVideoUrl(src) && await triggerAutoDownload(src)) return true;
    }

    // 禁止点击 Flow 页面原生 [批量下载] 按钮（原生按钮会触发浏览器另存为文件管理器弹框）
    console.log("[FlowUI] 暂未从当前批次容器提取到签名视频直链，继续等待直链就绪（不点击页面原生下载按钮以避免另存为弹框）");
    return false;
  }

  async function retrySavedVideo(task, rowIndex, lineIndex) {
    const binding = task.mediaBindings?.[lineIndex];
    console.log(`[FlowUI] [retrySavedVideo] 开始重试任务行: Row=${rowIndex}, Line=${lineIndex}, binding=`, binding);
    if (binding?.schema !== 2 || !binding.mediaIds?.length) {
      console.warn(`[FlowUI] [retrySavedVideo] 尚无已绑定的 mediaIds (mediaIds.length=${binding?.mediaIds?.length || 0})，清除空绑定以重新提交或认领...`);
      if (task.mediaBindings) task.mediaBindings[lineIndex] = null;
      return false;
    }
    binding.downloading = false;
    if (task.downloadIds?.[lineIndex]) {
      const existing = await sendToExtension("getDownloadStatus", { downloadId: task.downloadIds[lineIndex] });
      console.log(`[FlowUI] [retrySavedVideo] 检查已有 downloadId=${task.downloadIds[lineIndex]} 状态:`, existing);
      if (existing?.state === "complete") {
        task.downloaded[lineIndex] = true;
        updateLineStatus(rowIndex, lineIndex, "success", "对应视频下载已完成");
        return true;
      }
      if (existing?.state === "in_progress") {
        updateLineStatus(rowIndex, lineIndex, "generating", "等待对应 ID 的下载完成...");
        return true;
      }
      task.downloadIds[lineIndex] = null;
    }
    binding.downloadInitiated = false;
    const mediaId = binding.readyIds?.[0] || binding.mediaIds?.[0];
    let url = binding.urls?.[mediaId];
    if (url && !isValidFlowVideoUrl(url)) {
      console.warn(`[FlowUI] [retrySavedVideo] 清除已损坏/缺少签名的旧缓存 URL: ${url}`);
      delete binding.urls[mediaId];
      url = null;
    }
    if (!url && mediaId && discoveredVideoUrlsById.has(mediaId)) {
      const cached = discoveredVideoUrlsById.get(mediaId);
      if (isValidFlowVideoUrl(cached)) {
        url = cached;
        binding.urls = binding.urls || {};
        binding.urls[mediaId] = cached;
      }
    }
    for (const video of document.querySelectorAll("flow-video-tile video, flow-grid-tile-container video, video")) {
      const candidate = (video.getAttribute("src") || video.currentSrc || video.src || "").trim().replace(/&amp;/g, "&");
      if (candidate && isValidFlowVideoUrl(candidate) && mediaIdFromVideoUrl(candidate) === mediaId) {
        console.log(`[FlowUI] [retrySavedVideo] 从 DOM 视频图块找到最新完整签名 URL: ${candidate.substring(0, 80)}`);
        url = candidate;
        discoveredVideoUrlsById.set(mediaId, candidate);
        if (!binding.readyIds.includes(mediaId)) binding.readyIds.push(mediaId);
        binding.urls = binding.urls || {};
        binding.urls[mediaId] = candidate;
      }
    }
    console.log(`[FlowUI] [retrySavedVideo] readyMediaId=${mediaId}, boundUrl=${url}`);
    if (!mediaId || !url || !isValidFlowVideoUrl(url)) {
      console.warn(`[FlowUI] [retrySavedVideo] 缺少就绪或有效签名的 url (mediaId=${mediaId}, url=${url})，尝试悬停对应缩略图并等待完整直链...`);
      for (const img of document.querySelectorAll("img.thumbnail, img[src*='flow-content.google/image/'], img[src*='flow.google.com/asb/']")) {
        if (mediaIdFromImageThumbnailUrl(img.getAttribute("src") || img.src) === mediaId || isVideoThumbnailImg(img)) {
          triggerTileHover(img);
        }
      }
      updateLineStatus(rowIndex, lineIndex, "generating", "已取得媒体 ID，等待获取完整签名视频直链...");
      return true;
    }
    updateLineStatus(rowIndex, lineIndex, "generating", "重试下载已确认完成的媒体 ID...");
    return triggerAutoDownload(url, mediaId);
  }

  function resolveAbsoluteDesktopTargetPath(task) {
    if (!task || typeof task !== "object") return "";
    const cands = [task.target_video_path, task.download_path];
    for (const raw of cands) {
      const s = String(raw || "").trim();
      if (!s) continue;
      if (/^[a-zA-Z]:[\\/]/.test(s) && s.toLowerCase().endsWith(".mp4")) {
        return s;
      }
    }
    return "";
  }

  function bytesToBase64Chunked(bytes) {
    let binary = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
    }
    return btoa(binary);
  }

  async function saveFlowVideoViaDesktop(cleanUrl, absTargetPath) {
    if (!absTargetPath || !isDesktopWsConnected()) {
      return { success: false, error: "桌面端未连接或无目标路径" };
    }
    // 通道 1：桌面端 Python 直接流式下载至目标路径（零浏览器下载、零另存为弹框、直接落盘项目目录）
    if (typeof desktopFlowDownload === "function") {
      try {
        const directRes = await desktopFlowDownload(cleanUrl, absTargetPath, 90000);
        if (directRes && directRes.success) {
          console.log(`[FlowUI] [DesktopDirect] ✅ 桌面端直链下载成功: ${directRes.saved_path} (${directRes.size || 0} bytes)`);
          return { success: true, saved_path: directRes.saved_path || absTargetPath, channel: "desktop_direct" };
        }
        console.log(`[FlowUI] [DesktopDirect] 直链需要浏览器登录态/代理，自动切换为浏览器抓包分片直传桌面:`, directRes?.error || "");
      } catch (e) {
        console.warn("[FlowUI] [DesktopDirect] 直链通道异常:", e);
      }
    }

    // 通道 2：利用浏览器登录态抓取视频字节，分片经 WebSocket 直传桌面端落盘（依然零浏览器下载、零另存为弹框）
    if (typeof desktopFlowVideoChunk !== "function") {
      return { success: false, error: "分片直传通道未就绪" };
    }

    let rawBytes = null;
    let b64Full = "";
    // 2a) 优先页面内 fetch（同源或允许 CORS 时最快）
    try {
      const resp = await fetch(cleanUrl, { credentials: "include" });
      if (resp.ok) {
        const ctype = (resp.headers.get("content-type") || "").toLowerCase();
        if (!ctype.startsWith("text/") && !ctype.includes("xml") && !ctype.includes("json")) {
          const buf = await resp.arrayBuffer();
          if (buf && buf.byteLength >= 10240) {
            const u8 = new Uint8Array(buf);
            let k = 0;
            while (k < Math.min(64, u8.length) && (u8[k] === 32 || u8[k] === 9 || u8[k] === 10 || u8[k] === 13)) k++;
            if (k < u8.length && u8[k] !== 60 && u8[k] !== 123) {
              rawBytes = u8;
            }
          }
        }
      }
    } catch (_) {}

    // 2b) 若页面 CORS 限制，则由后台 Service Worker 带 Cookie 抓取（host_permissions 免受 CORS 限制）
    if (!rawBytes) {
      try {
        const bgRes = await sendToExtension("fetchFlowVideoBase64", { url: cleanUrl });
        if (bgRes && bgRes.ok && bgRes.base64) {
          b64Full = bgRes.base64;
        } else {
          return { success: false, error: bgRes?.error || "浏览器后台抓取视频失败" };
        }
      } catch (e) {
        return { success: false, error: String(e?.message || e) };
      }
    }

    const uploadId = "flup_" + Math.random().toString(36).slice(2, 10) + "_" + Date.now().toString(36);
    const startRes = await desktopFlowVideoChunk({ phase: "start", upload_id: uploadId, target_path: absTargetPath }, 15000);
    if (!startRes || !startRes.success) {
      return { success: false, error: startRes?.error || "启动桌面分片写入失败" };
    }
    try {
      if (rawBytes) {
        const CHUNK_BYTES = 384 * 1024;
        for (let off = 0; off < rawBytes.length; off += CHUNK_BYTES) {
          const slice = rawBytes.subarray(off, Math.min(rawBytes.length, off + CHUNK_BYTES));
          const cRes = await desktopFlowVideoChunk({
            phase: "chunk",
            upload_id: uploadId,
            data: bytesToBase64Chunked(slice)
          }, 30000);
          if (!cRes || !cRes.success) {
            throw new Error(cRes?.error || "桌面分片写入中断");
          }
        }
      } else if (b64Full) {
        // base64 必须按 4 的倍数切片以保证每片可独立解码
        const B64_CHUNK = 512 * 1024;
        for (let off = 0; off < b64Full.length; off += B64_CHUNK) {
          const piece = b64Full.slice(off, off + B64_CHUNK);
          const cRes = await desktopFlowVideoChunk({
            phase: "chunk",
            upload_id: uploadId,
            data: piece
          }, 30000);
          if (!cRes || !cRes.success) {
            throw new Error(cRes?.error || "桌面分片写入中断");
          }
        }
      }
      const finRes = await desktopFlowVideoChunk({ phase: "finish", upload_id: uploadId }, 20000);
      if (!finRes || !finRes.success) {
        throw new Error(finRes?.error || "桌面分片收尾校验失败");
      }
      console.log(`[FlowUI] [DesktopChunk] ✅ 浏览器抓包分片直存成功: ${finRes.saved_path} (${finRes.size || 0} bytes)`);
      return { success: true, saved_path: finRes.saved_path || absTargetPath, channel: "desktop_ws_chunks" };
    } catch (err) {
      try { await desktopFlowVideoChunk({ phase: "abort", upload_id: uploadId }, 5000); } catch (_) {}
      return { success: false, error: String(err?.message || err) };
    }
  }

  const FLOW_MEDIA_UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const rejectedAsbSuffixes = new Set();

  function redactFlowUrlForLog(url) {
    if (typeof url !== "string" || !url) return "";
    try {
      const u = new URL(url);
      if (u.searchParams.has("Signature")) {
        u.searchParams.set("Signature", "[redacted]");
      }
      return u.toString();
    } catch (_) {
      return url.replace(/(Signature=)[^&\s"'<>]+/gi, "$1[redacted]");
    }
  }

  function getEffectiveTaskResolution(task) {
    const raw = String(
      task?.resolution ||
      task?.video_resolution ||
      task?._resolution_label ||
      state?.settings?.resolution ||
      "VIDEO_RESOLUTION_720P"
    ).toUpperCase();
    if (raw.includes("360")) return "360p";
    if (raw.includes("1080")) return "1080p";
    return "720p";
  }

  function isFlowAsbUrl(value) {
    try {
      const u = new URL(String(value || ""));
      return u.hostname === "flow.google.com" && u.pathname.startsWith("/asb/");
    } catch (_) {
      return false;
    }
  }

  function isFlowContentVideoUrl(value) {
    try {
      const u = new URL(String(value || ""));
      return u.hostname === "flow-content.google" && /^\/video\/[a-zA-Z0-9_-]+$/.test(u.pathname);
    } catch (_) {
      return false;
    }
  }

  function getCurrentFlowProjectUuidFromLocation() {
    try {
      const m = String(location.pathname || "").match(/\/project\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i);
      return m ? m[1].toLowerCase() : "";
    } catch (_) {
      return "";
    }
  }

  function isUuidClaimedByOtherTask(uuid, rowIndex, lineIndex) {
    const clean = String(uuid || "").trim().toLowerCase();
    if (!clean || !Array.isArray(state?.tasks)) return false;
    for (let r = 0; r < state.tasks.length; r++) {
      const t = state.tasks[r];
      const bindings = t?.mediaBindings;
      if (!Array.isArray(bindings)) continue;
      for (let l = 0; l < bindings.length; l++) {
        if (r === rowIndex && l === lineIndex) continue;
        const b = bindings[l];
        if (!b || !Array.isArray(b.mediaIds)) continue;
        const claimed = t.downloaded?.[l] || b.downloadInitiated || b.downloading || t.downloadIds?.[l];
        if (!claimed) continue;
        if (b.mediaIds.some(id => String(id || "").trim().toLowerCase() === clean)) {
          return true;
        }
      }
    }
    return false;
  }

  function collectCandidateOriginalUuids(asbMediaId, binding, rowIndex, lineIndex) {
    const projUuid = getCurrentFlowProjectUuidFromLocation();
    const out = [];
    const seen = new Set();
    const pushUuid = (raw) => {
      const s = String(raw || "").trim().toLowerCase();
      if (!FLOW_MEDIA_UUID_RE.test(s)) return;
      if (s === projUuid || seen.has(s)) return;
      if (isUuidClaimedByOtherTask(s, rowIndex, lineIndex)) return;
      seen.add(s);
      out.push(s);
    };

    try {
      if (typeof window.__flowProxyLookupUuidForAsb === "function" && asbMediaId) {
        pushUuid(window.__flowProxyLookupUuidForAsb(asbMediaId));
      }
    } catch (_) {}

    try {
      const videos = typeof document !== "undefined" && typeof document.querySelectorAll === "function"
        ? Array.from(document.querySelectorAll("flow-video-tile video, flow-grid-tile-container video, video"))
        : [];
      const vEl = videos.find(v => {
        const vSrc = (typeof v?.getAttribute === "function" ? v.getAttribute("src") : null) || v?.currentSrc || v?.src || "";
        return vSrc && mediaIdFromVideoUrl(vSrc) === asbMediaId;
      });
      const tile = vEl && typeof vEl.closest === "function"
        ? (vEl.closest("flow-video-tile") || vEl.closest("flow-grid-tile-container"))
        : null;
      if (tile) {
        const attrNames = ["data-media-id", "data-asset-id", "data-tile-id", "data-generation-id", "data-id"];
        const nodes = [tile];
        if (typeof tile.closest === "function") {
          const outer = tile.closest("flow-grid-tile-container");
          if (outer && outer !== tile) nodes.push(outer);
        }
        if (typeof tile.querySelectorAll === "function") {
          tile.querySelectorAll("[data-media-id], [data-asset-id], [data-tile-id], [data-generation-id]").forEach(n => nodes.push(n));
        }
        for (const n of nodes) {
          for (const attr of attrNames) {
            const val = typeof n?.getAttribute === "function" ? n.getAttribute(attr) : "";
            if (!val) continue;
            if (FLOW_MEDIA_UUID_RE.test(val.trim())) {
              pushUuid(val);
            } else {
              const m = val.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i);
              if (m) pushUuid(m[0]);
            }
          }
        }
        const thumbImg = typeof tile.querySelector === "function"
          ? tile.querySelector("img.thumbnail, img[src*='flow-content.google/image/'], img[src*='flow.google.com/asb/']")
          : null;
        const thumbSrc = thumbImg ? ((typeof thumbImg.getAttribute === "function" ? thumbImg.getAttribute("src") : null) || thumbImg.src || "").trim().replace(/&amp;/g, "&") : "";
        if (thumbSrc) {
          const thumbId = mediaIdFromImageThumbnailUrl(thumbSrc);
          if (thumbId) {
            if (FLOW_MEDIA_UUID_RE.test(thumbId)) {
              pushUuid(thumbId);
            } else if (typeof window.__flowProxyLookupUuidForAsb === "function") {
              pushUuid(window.__flowProxyLookupUuidForAsb(thumbId));
            }
          }
        }
      }
    } catch (_) {}

    if (Array.isArray(binding?.mediaIds)) {
      for (const id of binding.mediaIds) pushUuid(id);
    }
    if (binding?.urls && typeof binding.urls === "object") {
      for (const id of Object.keys(binding.urls)) pushUuid(id);
    }
    return out;
  }

  function findCachedOriginalVideoUrl(uuids, binding) {
    for (const uuid of uuids) {
      const fromBinding = binding?.urls?.[uuid];
      if (fromBinding && isFlowContentVideoUrl(fromBinding) && isValidFlowVideoUrl(fromBinding)) {
        return { url: fromBinding, mediaId: uuid, source: "cached_original" };
      }
      const fromDiscovered = discoveredVideoUrlsById.get(uuid);
      if (fromDiscovered && isFlowContentVideoUrl(fromDiscovered) && isValidFlowVideoUrl(fromDiscovered)) {
        return { url: fromDiscovered, mediaId: uuid, source: "cached_original" };
      }
    }
    return null;
  }

  function buildAsbUpgradeCandidates(originalUrl, wantRes) {
    try {
      const parsed = new URL(originalUrl);
      const m = parsed.pathname.match(/^(\/asb\/[a-zA-Z0-9_-]+)(=.+)?$/);
      if (!m) return [originalUrl];
      const base = `${parsed.origin}${m[1]}`;
      const suffixes = wantRes === "1080p" ? ["=dv", "=m37", "=m22", "=mm,37,22"] : ["=dv", "=m22", "=mm,22"];
      const list = [];
      for (const s of suffixes) {
        if (rejectedAsbSuffixes.has(s)) continue;
        const cand = `${base}${s}`;
        if (cand !== originalUrl) list.push(cand);
      }
      list.push(originalUrl);
      return list;
    } catch (_) {
      return [originalUrl];
    }
  }

  async function checkAsbHeadAllowed(candidateUrl, suffix) {
    if (typeof fetch !== "function") return { allowed: true };
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => { try { controller.abort(); } catch (_) {} }, 5000) : null;
    try {
      const resp = await fetch(candidateUrl, {
        method: "HEAD",
        redirect: "manual",
        credentials: "include",
        cache: "no-store",
        ...(controller ? { signal: controller.signal } : {}),
      });
      if (!resp) return { allowed: true };
      if (resp.type === "opaqueredirect" || resp.status === 0 || resp.status === 200 || resp.status === 206 || (resp.status >= 300 && resp.status < 400)) {
        return { allowed: true };
      }
      if (resp.status === 400 || resp.status === 401 || resp.status === 403) {
        if (suffix) rejectedAsbSuffixes.add(suffix);
        return { allowed: false, transient: false };
      }
      if (resp.status === 404 || resp.status === 503) {
        return { allowed: false, transient: true };
      }
      return { allowed: true };
    } catch (_) {
      return { allowed: true };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  function probeVideoStreamDimensions(videoUrl, timeoutMs = 7000) {
    if (typeof document === "undefined" || typeof document.createElement !== "function") {
      return Promise.resolve({ ok: false, reason: "UNSUPPORTED" });
    }
    let v;
    try {
      v = document.createElement("video");
    } catch (_) {
      return Promise.resolve({ ok: false, reason: "UNSUPPORTED" });
    }
    if (!v || typeof v.addEventListener !== "function") {
      return Promise.resolve({ ok: false, reason: "UNSUPPORTED" });
    }
    return new Promise((resolve) => {
      let settled = false;
      const finish = (res) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        try { v.removeEventListener?.("loadedmetadata", onLoaded); } catch (_) {}
        try { v.removeEventListener?.("error", onError); } catch (_) {}
        try { v.removeAttribute?.("src"); } catch (_) {}
        try { v.src = ""; } catch (_) {}
        try { v.load?.(); } catch (_) {}
        resolve(res);
      };
      const onLoaded = () => {
        finish({ ok: true, width: Number(v.videoWidth) || 0, height: Number(v.videoHeight) || 0 });
      };
      const onError = () => finish({ ok: false, reason: "ERROR" });
      const timer = setTimeout(() => finish({ ok: false, reason: "TIMEOUT" }), Math.max(1000, timeoutMs));
      v.muted = true;
      v.playsInline = true;
      v.preload = "metadata";
      v.addEventListener("loadedmetadata", onLoaded, { once: true });
      v.addEventListener("error", onError, { once: true });
      try {
        v.src = videoUrl;
        if (typeof v.load === "function") v.load();
      } catch (_) {
        finish({ ok: false, reason: "ERROR" });
      }
    });
  }

  function matchesPromptSnippet(taskPromptClean, snippet) {
    if (!taskPromptClean || taskPromptClean.length < 6 || !snippet) return false;
    const cleanSnip = String(snippet).replace(/\s+/g, "");
    if (!cleanSnip) return false;
    const needle = taskPromptClean.slice(0, Math.min(20, taskPromptClean.length));
    return cleanSnip.includes(needle) || taskPromptClean.includes(cleanSnip.slice(0, Math.min(20, cleanSnip.length)));
  }

  // 解析最佳高清下载直链：非 360p 任务命中 /asb/=mm,22,18,15 预览流时，
  // 1) 优先通过 as29s RPC 获取 GCS 原始 flow-content.google/video/<uuid> 直链（与手动点下载同源，绝不降级 360p）；
  // 2) 若无可用 UUID 或 RPC 不可用，则探测 /asb/ 不降级变体并实测 videoWidth/videoHeight 等待高清就绪。
  async function resolveBestFlowDownloadUrl({ cleanUrl, mediaId, task, binding, rowIndex, lineIndex }) {
    if (isFlowContentVideoUrl(cleanUrl)) {
      return { url: cleanUrl, mediaId, source: "direct_original" };
    }
    const wantRes = getEffectiveTaskResolution(task);
    if (wantRes === "360p") {
      return { url: cleanUrl, mediaId, source: "target_360p" };
    }
    if (!isFlowAsbUrl(cleanUrl)) {
      return { url: cleanUrl, mediaId, source: "passthrough" };
    }

    const candidateUuids = collectCandidateOriginalUuids(mediaId, binding, rowIndex, lineIndex);
    const cachedHit = findCachedOriginalVideoUrl(candidateUuids, binding);
    if (cachedHit) {
      console.log(`[FlowUI] [AutoDownload] ✨ 命中已缓存 GCS 原始高清直链 (mediaId=${cachedHit.mediaId})，跳过 /asb/ 预览流`);
      return cachedHit;
    }

    const taskPromptClean = String(binding?.lineText || task?.text || "").replace(/\s+/g, "").slice(0, 40);
    if (candidateUuids.length > 0 && typeof window.__flowProxyResolveOriginalVideo === "function") {
      if (typeof updateLineStatus === "function" && !task?.downloaded?.[lineIndex]) {
        updateLineStatus(rowIndex, lineIndex, "generating", `视频已就绪，正在通过原片接口获取 ${wantRes} 高清直链...`);
      }
      for (let attempt = 1; attempt <= 3; attempt++) {
        if (!state.isRunning || isStopRequested) return { aborted: true };
        const freshCache = findCachedOriginalVideoUrl(candidateUuids, binding);
        if (freshCache) return freshCache;

        let firstValid = null;
        let anyTransient = false;
        let hitFatal = false;
        for (const uuid of candidateUuids) {
          if (!state.isRunning || isStopRequested) return { aborted: true };
          let res = null;
          try {
            res = await window.__flowProxyResolveOriginalVideo(uuid, { timeoutMs: 12000 });
          } catch (err) {
            res = { ok: false, error: String(err?.message || "ERR") };
          }
          if (res?.ok && res.url && isFlowContentVideoUrl(res.url) && isValidFlowVideoUrl(res.url)) {
            const sizeMb = res.fileSize ? `${(res.fileSize / (1024 * 1024)).toFixed(2)} MB` : "未知大小";
            if (candidateUuids.length === 1 || matchesPromptSnippet(taskPromptClean, res.promptSnippet)) {
              console.log(`[FlowUI] [AutoDownload] ✨ 已通过 as29s 获取 GCS 原始高清直链 (mediaId=${uuid}, size=${sizeMb}, 尝试=${attempt}/3)，跳过 /asb/ 预览流`);
              return { url: res.url, mediaId: uuid, source: "as29s_original", fileSize: res.fileSize || 0 };
            }
            if (!firstValid) firstValid = { url: res.url, mediaId: uuid, sizeMb, fileSize: res.fileSize || 0 };
          } else if (res?.fatal || res?.error === "MISSING_XSRF" || res?.error === "NO_FETCH") {
            console.warn(`[FlowUI] [AutoDownload] ⚠️ as29s 原片接口不可用 (${res?.error || "fatal"})，转入 /asb/ 分辨率实测兜底`);
            hitFatal = true;
            break;
          } else {
            anyTransient = true;
            console.log(`[FlowUI] [AutoDownload] ⏳ as29s 暂未返回视频直链 (uuid=${uuid}, reason=${res?.error || "unknown"}, 尝试=${attempt}/3)`);
          }
        }
        if (firstValid) {
          console.log(`[FlowUI] [AutoDownload] ✨ 已通过 as29s 获取 GCS 原始高清直链 (mediaId=${firstValid.mediaId}, size=${firstValid.sizeMb}, 尝试=${attempt}/3)，跳过 /asb/ 预览流`);
          return { url: firstValid.url, mediaId: firstValid.mediaId, source: "as29s_original", fileSize: firstValid.fileSize };
        }
        if (hitFatal || !anyTransient) break;
        if (attempt < 3) await delay(1500);
      }
    } else if (candidateUuids.length === 0) {
      console.log(`[FlowUI] [AutoDownload] ℹ️ 未找到 /asb/ 对应的媒体 UUID，跳过 as29s，启用 /asb/ 分辨率实测兜底 (目标=${wantRes})`);
    }

    const minShortEdge = wantRes === "1080p" ? 900 : 600;
    const maxWaitMs = Number(window.__flowAsbHdMaxWaitMs) > 0 ? Number(window.__flowAsbHdMaxWaitMs) : 45000;
    const retryIntervalMs = Number(window.__flowAsbHdRetryMs) > 0 ? Number(window.__flowAsbHdRetryMs) : 3000;
    const probeTimeoutMs = Number(window.__flowAsbHdProbeMs) > 0 ? Number(window.__flowAsbHdProbeMs) : 7000;
    const startAt = Date.now();
    let lastW = 0;
    let lastH = 0;
    let round = 0;

    while (state.isRunning && !isStopRequested) {
      round += 1;
      const lateUuids = collectCandidateOriginalUuids(mediaId, binding, rowIndex, lineIndex);
      const lateCache = findCachedOriginalVideoUrl(lateUuids, binding);
      if (lateCache) {
        console.log(`[FlowUI] [AutoDownload] ✨ 等待期间捕获到 GCS 原始高清直链 (mediaId=${lateCache.mediaId})，立即切换下载`);
        return lateCache;
      }

      const candidates = buildAsbUpgradeCandidates(cleanUrl, wantRes);
      let sawUnsupported = false;
      for (const cand of candidates) {
        if (!state.isRunning || isStopRequested) return { aborted: true };
        const isOrig = cand === cleanUrl;
        if (!isOrig) {
          const eqIdx = cand.lastIndexOf("=");
          const suffix = eqIdx >= 0 ? cand.slice(eqIdx) : "";
          if (suffix && rejectedAsbSuffixes.has(suffix)) continue;
          const headRes = await checkAsbHeadAllowed(cand, suffix);
          if (!headRes.allowed) continue;
        } else if (round > 1 && typeof fetch === "function") {
          try {
            await fetch(cand, { method: "HEAD", cache: "reload", redirect: "manual", credentials: "include" });
          } catch (_) {}
        }

        const probe = await probeVideoStreamDimensions(cand, probeTimeoutMs);
        if (probe.reason === "UNSUPPORTED") {
          sawUnsupported = true;
          break;
        }
        if (probe.ok && probe.width > 0 && probe.height > 0) {
          const shortEdge = Math.min(probe.width, probe.height);
          const tag = isOrig ? "原链" : cand.slice(cand.lastIndexOf("="));
          if (shortEdge >= minShortEdge) {
            console.log(`[FlowUI] [AutoDownload] ✅ /asb/ 分辨率实测通过 (${probe.width}×${probe.height}, 变体=${tag}, 耗时=${((Date.now() - startAt) / 1000).toFixed(1)}s)`);
            return { url: cand, mediaId, source: isOrig ? "asb_verified" : "asb_upgraded", width: probe.width, height: probe.height };
          }
          lastW = probe.width;
          lastH = probe.height;
          console.log(`[FlowUI] [AutoDownload] ⏳ /asb/ 变体(${tag}) 当前仅 ${probe.width}×${probe.height}（目标 ${wantRes}），暂不抢下...`);
        }
      }
      if (sawUnsupported) break;
      const elapsedMs = Date.now() - startAt;
      if (elapsedMs >= maxWaitMs) break;
      if (typeof updateLineStatus === "function" && !task?.downloaded?.[lineIndex]) {
        const curLabel = lastW ? `${lastW}×${lastH}` : "探测中";
        updateLineStatus(rowIndex, lineIndex, "generating", `当前预览流仅 ${curLabel}，正在等待 ${wantRes} 就绪 (${Math.round(elapsedMs / 1000)}s/${Math.round(maxWaitMs / 1000)}s)...`);
      }
      await delay(retryIntervalMs);
    }

    if (!state.isRunning || isStopRequested) return { aborted: true };
    console.warn(`[FlowUI] [AutoDownload] ⚠️ 等待 ${Math.round(maxWaitMs / 1000)}s 后仍未拿到 ${wantRes}（最后实测=${lastW ? `${lastW}×${lastH}` : "未知"}），退回下载原可用流避免卡死批次`);
    return { url: cleanUrl, mediaId, source: "asb_fallback_timeout" };
  }

  async function triggerAutoDownload(videoUrl, mediaName) {
    if (!state.isRunning) {
      console.warn("[FlowUI] [AutoDownload] 🚫 拒绝下载: state.isRunning 为 false (批量任务已停止)");
      return false;
    }
    if (typeof videoUrl !== "string") {
      console.warn("[FlowUI] [AutoDownload] 🚫 拒绝下载: videoUrl 不是有效字符串", videoUrl);
      return false;
    }
    const cleanUrl = videoUrl.trim().replace(/&amp;/g, "&");
    if (!isValidFlowVideoUrl(cleanUrl)) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 视频 URL 缺少完整签名参数 (防止下载成错误 .xml)! URL: ${cleanUrl}`);
      return false;
    }
    const mediaId = mediaIdFromVideoUrl(cleanUrl);
    if (mediaId) discoveredVideoUrlsById.set(mediaId, cleanUrl);
    console.log(`[FlowUI] [AutoDownload] 🔍 尝试自动下载: videoUrl=${cleanUrl.substring(0, 100)}, mediaId=${mediaId}, 传入mediaName=${mediaName || '未指定'}`);
    if (!mediaId) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 无法从 URL 解析出有效的 mediaId! URL: ${cleanUrl}`);
      return false;
    }
    if (mediaName && mediaName !== mediaId) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 传入的 mediaName (${mediaName}) 与从 URL 解析出的 mediaId (${mediaId}) 不一致!`);
      return false;
    }
    let match = findMediaBinding(mediaId);
    if (!match && state.isRunning) {
      const activeTask = state.tasks[state.currentIndex];
      const activeBinding = activeTask?.mediaBindings?.[state.currentLineIndex];
      const isGenerating = activeTask?.status?.[state.currentLineIndex] === "generating" && !activeTask?.downloaded?.[state.currentLineIndex];
      if (isGenerating && activeBinding && !activeBinding.downloading && !activeBinding.downloadInitiated && (!activeBinding.readyIds || activeBinding.readyIds.length === 0) && !isStaticShowcaseAsset(cleanUrl)) {
        const isFlowProjectVideoUrl = /^https:\/\/flow-content\.google\/video\/[a-zA-Z0-9_-]+/i.test(cleanUrl) || /^https:\/\/flow\.google\.com\/asb\/[a-zA-Z0-9_-]+/i.test(cleanUrl);
        const matchingVideoEl = Array.from(document.querySelectorAll("flow-video-tile video, flow-grid-tile-container video, video")).find(v => {
          if (!v) return false;
          const vSrc = (typeof v.getAttribute === "function" ? v.getAttribute("src") : null) || v.currentSrc || v.src;
          const hasTileParent = isFlowProjectVideoUrl || (typeof v.closest === "function" ? !!(v.closest("flow-video-tile") || (v.closest("flow-grid-tile-container") && !v.closest("flow-image-tile"))) : true);
          return mediaIdFromVideoUrl(vSrc) === mediaId && hasTileParent;
        });
        if (!wasVideoSeen(cleanUrl, matchingVideoEl) && (matchingVideoEl || isFlowProjectVideoUrl)) {
          console.log(`[FlowUI] 🎯 [AutoDownload] 验证新生成的 Flow 视频属于当前任务! 自动关联绑定: mediaId=${mediaId}, Row=${state.currentIndex}, Line=${state.currentLineIndex}`);
          activeBinding.mediaIds = Array.isArray(activeBinding.mediaIds) ? activeBinding.mediaIds : [];
          if (!activeBinding.mediaIds.includes(mediaId)) activeBinding.mediaIds.push(mediaId);
          if (!activeBinding.readyIds.includes(mediaId)) activeBinding.readyIds.push(mediaId);
          activeBinding.urls = activeBinding.urls || {};
          activeBinding.urls[mediaId] = cleanUrl;
          await saveState();
          match = { task: activeTask, binding: activeBinding, rowIndex: state.currentIndex, lineIndex: state.currentLineIndex };
        }
      }
    }
    if (!match) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 未在任何任务行中找到已绑定 mediaId=${mediaId} 的记录! 当前任务绑定列表:`, state.tasks.map((t, i) => ({ rowIndex: i, bindings: t.mediaBindings })));
      return false;
    }
    const { task, binding, rowIndex, lineIndex } = match;
    console.log(`[FlowUI] [AutoDownload] 🎯 匹配到任务行: Row=${rowIndex}, Line=${lineIndex}, 关联图片=[${task.image?.displayName || '未命名'}], 目标文件名=${binding.downloadPath}`);
    if (rowIndex !== state.currentIndex || lineIndex !== state.currentLineIndex) {
      console.log(`[FlowUI] [AutoDownload] ℹ️ 提示: 此就绪视频属于任务 Row=${rowIndex}, Line=${lineIndex} (当前队列处理指针为 Row=${state.currentIndex}, Line=${state.currentLineIndex})，继续为该任务行独立执行下载保存，绝不丢弃！`);
    }
    if (!binding.readyIds.includes(mediaId)) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: mediaId (${mediaId}) 尚未就绪 (不在 readyIds 中)! 当前 readyIds:`, binding.readyIds);
      return false;
    }
    if (binding.downloading || binding.downloadInitiated) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 任务已发起下载或正在下载中 (downloading=${!!binding.downloading}, downloadInitiated=${!!binding.downloadInitiated})`);
      return false;
    }
    if (inFlightOrCompletedDownloads.has(`media:${mediaId}`) || (binding.submissionId && inFlightOrCompletedDownloads.has(`sub:${binding.submissionId}`))) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 媒体 (${mediaId}) 已在下载队列或已完成下载，跳过重复触发`);
      return false;
    }
    if (task.downloaded?.[lineIndex]) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 任务行已被标记为已下载完成 (downloaded=true)`);
      return false;
    }
    if (task.downloadIds?.[lineIndex]) {
      console.warn(`[FlowUI] [AutoDownload] 🚫 拒绝下载: 任务行已有活跃下载 ID (${task.downloadIds[lineIndex]})`);
      return false;
    }
    if (!binding.downloadPath) {
      console.error(`[FlowUI] [AutoDownload] ❌ 失败: 此任务缺少已绑定的下载文件名 (downloadPath 为空)`);
      updateLineStatus(rowIndex, lineIndex, "failed", "此任务缺少已绑定的下载文件名，已停止下载");
      return false;
    }
    binding.downloading = true;
    binding.downloadInitiated = true;
    inFlightOrCompletedDownloads.add(`media:${mediaId}`);
    if (binding.submissionId) inFlightOrCompletedDownloads.add(`sub:${binding.submissionId}`);
    const origWasInDownloaded = downloadedUrlsSet.has(cleanUrl);
    markDownloadedUrl(cleanUrl);
    let downloadUrl = cleanUrl;
    let downloadMediaId = mediaId;
    try {
      const resolved = await resolveBestFlowDownloadUrl({ cleanUrl, mediaId, task, binding, rowIndex, lineIndex });
      if (resolved?.aborted || !state.isRunning) {
        binding.downloadInitiated = false;
        inFlightOrCompletedDownloads.delete(`media:${mediaId}`);
        if (binding.submissionId) inFlightOrCompletedDownloads.delete(`sub:${binding.submissionId}`);
        if (!origWasInDownloaded) downloadedUrlsSet.delete(cleanUrl);
        return false;
      }
      if (resolved?.url && isValidFlowVideoUrl(resolved.url)) {
        downloadUrl = resolved.url;
        downloadMediaId = resolved.mediaId || mediaIdFromVideoUrl(downloadUrl) || mediaId;
      }
      if (downloadMediaId !== mediaId) {
        inFlightOrCompletedDownloads.add(`media:${downloadMediaId}`);
        binding.mediaIds = Array.isArray(binding.mediaIds) ? binding.mediaIds : [];
        if (!binding.mediaIds.includes(downloadMediaId)) binding.mediaIds.push(downloadMediaId);
        binding.readyIds = Array.isArray(binding.readyIds) ? binding.readyIds : [];
        if (!binding.readyIds.includes(downloadMediaId)) binding.readyIds.push(downloadMediaId);
        binding.urls = binding.urls || {};
        binding.urls[downloadMediaId] = downloadUrl;
      }
      if (downloadUrl !== cleanUrl) markDownloadedUrl(downloadUrl);
      if (isFlowAsbUrl(cleanUrl)) markDownloadedUrl(`https://flow.google.com/asb/${mediaId}`);

      task.videoUrls = task.videoUrls || [];
      task.videoUrls[lineIndex] = downloadUrl;
      await saveState();

      // 统一走浏览器原生下载：严格保存到用户浏览器设置的指定下载路径下的 Flow/<任务文件夹>/<文件名>.mp4，
      // 避免跨路径权限/网络/代理冲突导致下载出错。
      const finalRelDownloadPath = resolveDownloadPath(binding.downloadPath || task.download_path, {
        image: task?.image,
        rowIndex,
        lineIndex,
        projectName: task?.project_name || ""
      });
      binding.downloadPath = finalRelDownloadPath;
      const flatFileName = finalRelDownloadPath.split("/").pop() || `${String(rowIndex + 1).padStart(2, "0")}.mp4`;

      console.log(`[FlowUI] [AutoDownload] 🚀 发送浏览器原生下载指令: URL=${redactFlowUrlForLog(downloadUrl)}, Filename=${finalRelDownloadPath}, MediaId=${downloadMediaId}, Source=${resolved?.source || "direct"}`);
      const result = await sendToExtension("download", {
        url: downloadUrl, filename: finalRelDownloadPath,
        task: { rowIndex, lineIndex, taskId: task.taskId, submissionId: binding.submissionId,
          mediaId: downloadMediaId, projectId: getStorageKey(), download_path: finalRelDownloadPath, flatFilename: flatFileName }
      });
      console.log("[FlowUI] [AutoDownload] 后台下载响应结果:", result);
      if (!result?.success) {
        binding.downloadInitiated = false;
        inFlightOrCompletedDownloads.delete(`media:${mediaId}`);
        if (downloadMediaId !== mediaId) inFlightOrCompletedDownloads.delete(`media:${downloadMediaId}`);
        if (binding.submissionId) inFlightOrCompletedDownloads.delete(`sub:${binding.submissionId}`);
        console.error(`[FlowUI] [AutoDownload] ❌ 对应视频下载失败: ${result?.error || "无下载响应"}`);
        updateLineStatus(rowIndex, lineIndex, "failed", `对应视频下载失败: ${result?.error || "无下载响应"}`);
        return false;
      }
      task.downloadIds = task.downloadIds || [];
      task.downloaded = task.downloaded || [];
      if (!task.downloaded[lineIndex]) {
        task.downloadIds[lineIndex] = result.downloadId;
      }
      // 同步把该视频卡片所属的缩略图 URL 登记进 downloadedUrlsSet，防止 /asb/ 缩略图与视频 ID 不同时被后续任务重复识别
      try {
        const vEl = Array.from(document.querySelectorAll("flow-video-tile video, flow-grid-tile-container video, video")).find(v => {
          const vSrc = (v.getAttribute("src") || v.currentSrc || v.src || "").trim().replace(/&amp;/g, "&");
          const vId = vSrc ? mediaIdFromVideoUrl(vSrc) : null;
          return vId && (vId === mediaId || vId === downloadMediaId);
        });
        if (vEl) {
          try {
            vEl.removeAttribute("autoplay");
            if (!vEl.paused) vEl.pause();
          } catch (_) {}
        }
        const tile = vEl && typeof vEl.closest === "function" ? (vEl.closest("flow-video-tile") || vEl.closest("flow-grid-tile-container")) : null;
        const thumbImg = tile ? tile.querySelector("img.thumbnail, img[src*='flow.google.com/asb/'], img[src*='flow-content.google/image/']") : null;
        const thumbSrc = thumbImg ? (thumbImg.getAttribute("src") || thumbImg.src || "").trim().replace(/&amp;/g, "&") : "";
        if (thumbSrc) markDownloadedUrl(thumbSrc);
      } catch (_) {}
      console.log(`[FlowUI] [AutoDownload] ✅ 下载请求已提交，等待完成或轮询结果: ID=${result.downloadId}`);
      if (!task.downloaded?.[lineIndex] && task.status?.[lineIndex] !== "failed") {
        updateLineStatus(rowIndex, lineIndex, "generating", `正在下载 ${binding.downloadPath}`);
      }
      await saveState();
      return true;
    } catch (err) {
      binding.downloadInitiated = false;
      inFlightOrCompletedDownloads.delete(`media:${mediaId}`);
      if (downloadMediaId !== mediaId) inFlightOrCompletedDownloads.delete(`media:${downloadMediaId}`);
      if (binding.submissionId) inFlightOrCompletedDownloads.delete(`sub:${binding.submissionId}`);
      throw err;
    } finally { binding.downloading = false; }
  }

  // 记录每个视频图块的悬停唤醒次数与时间戳，避免对已加载/已下载的旧视频重复悬停和后台解码播放
  const tileHoverHistory = new WeakMap();

  function pauseVideoQuietly(videoEl) {
    if (!videoEl) return;
    try {
      videoEl.removeAttribute("autoplay");
      if (!videoEl.paused) videoEl.pause();
    } catch (_) {}
  }

  // 模拟真实用户鼠标悬停，仅针对尚未加载出 <video src> 的新生成视频卡片唤醒懒加载预览机制 (严禁滚动页面、严禁唤醒旧视频)
  function triggerTileHover(tile) {
    if (!tile) return;
    // 严禁触碰任何图片卡片
    if (tile.tagName === "FLOW-IMAGE-TILE" || (tile.querySelector && tile.querySelector("flow-image-tile")) || (typeof tile.closest === "function" && tile.closest("flow-image-tile"))) {
      return;
    }

    const videoTile = tile.tagName === "FLOW-VIDEO-TILE"
      ? tile
      : ((typeof tile.closest === "function" && tile.closest("flow-video-tile")) || (tile.querySelector && tile.querySelector("flow-video-tile")) || tile);
    const gridContainer = typeof videoTile.closest === "function" ? videoTile.closest("flow-grid-tile-container") : null;

    // 1. 如果该卡片内部已经渲染出有效签名直链的 <video>，说明懒加载早已完成，无需再派发悬停事件；
    //    若该视频已在已下载/初始快照集合中，顺便暂停其后台播放以释放 GPU/CPU 解码占用
    const existingVideo = videoTile.querySelector && videoTile.querySelector("video");
    if (existingVideo) {
      const vSrc = (existingVideo.getAttribute("src") || existingVideo.currentSrc || existingVideo.src || "").trim().replace(/&amp;/g, "&");
      if (vSrc && isValidFlowVideoUrl(vSrc)) {
        const vId = mediaIdFromVideoUrl(vSrc);
        if (downloadedUrlsSet.has(vSrc) || (vId && inFlightOrCompletedDownloads.has(`media:${vId}`)) || wasVideoSeen(vSrc, existingVideo)) {
          pauseVideoQuietly(existingVideo);
        }
        return;
      }
    }

    const thumbImg = videoTile.tagName === "IMG" ? videoTile : (videoTile.querySelector && videoTile.querySelector("img.thumbnail, img[src*='flow-content.google/image/'], img[src*='flow.google.com/asb/']"));
    const thumbSrc = thumbImg ? (thumbImg.getAttribute("src") || thumbImg.src || "").trim().replace(/&amp;/g, "&") : "";

    // 2. 如果缩略图本身已在已下载快照中，或其对应的 mediaId 已经拿到视频直链 / 已下载，直接跳过
    if (thumbSrc) {
      if (downloadedUrlsSet.has(thumbSrc)) return;
      const thumbId = mediaIdFromImageThumbnailUrl(thumbSrc);
      if (thumbId && (inFlightOrCompletedDownloads.has(`media:${thumbId}`) || discoveredVideoUrlsById.has(thumbId))) {
        return;
      }
    }

    // 3. 对同一个未就绪的新卡片做节流限制（间隔 >= 2.5s，且同一缩略图最多尝试唤醒 5 次），防止高频重排和事件风暴
    const now = Date.now();
    const histKey = gridContainer || videoTile;
    const prev = tileHoverHistory.get(histKey);
    if (prev && prev.thumbSrc === thumbSrc) {
      if (now - prev.lastAt < 2500 || prev.count >= 5) return;
      prev.count += 1;
      prev.lastAt = now;
    } else {
      tileHoverHistory.set(histKey, { thumbSrc, count: 1, lastAt: now });
    }

    const elementsToTrigger = [
      gridContainer,
      videoTile,
      thumbImg,
      videoTile.querySelector && videoTile.querySelector(".pre-hover-overlay")
    ].filter(Boolean);

    let clientX = 100, clientY = 100;
    try {
      const targetForRect = thumbImg || videoTile;
      const rect = targetForRect.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        clientX = Math.round(rect.left + rect.width / 2);
        clientY = Math.round(rect.top + rect.height / 2);
      }
    } catch (_) {}

    const eventInit = {
      bubbles: true,
      cancelable: true,
      composed: true,
      view: window,
      clientX,
      clientY,
      screenX: clientX,
      screenY: clientY,
      buttons: 0
    };

    const pointerInit = {
      ...eventInit,
      pointerId: 1,
      width: 1,
      height: 1,
      pressure: 0,
      isPrimary: true,
      pointerType: "mouse"
    };

    const createEvt = (type, init) => {
      try {
        if (type.startsWith("pointer") && typeof PointerEvent === "function") {
          return new PointerEvent(type, init);
        }
        if (typeof MouseEvent === "function") {
          return new MouseEvent(type, init);
        }
      } catch (_) {}
      return { type, bubbles: true, cancelable: true, ...init };
    };

    for (const el of [...new Set(elementsToTrigger)]) {
      try {
        if (typeof PointerEvent === "function" || (typeof window !== "undefined" && typeof window.PointerEvent === "function")) {
          el.dispatchEvent(createEvt("pointerover", pointerInit));
          el.dispatchEvent(createEvt("pointerenter", pointerInit));
          el.dispatchEvent(createEvt("pointermove", pointerInit));
        }
        el.dispatchEvent(createEvt("mouseover", eventInit));
        el.dispatchEvent(createEvt("mouseenter", eventInit));
        el.dispatchEvent(createEvt("mousemove", eventInit));
      } catch (_) {}
    }
  }

  // DOM 视频观察器：监听页面 <video> 标签及视频缩略图 <img class="thumbnail"> 渲染
  function setupDomVideoWatcher() {
    console.log("[FlowUI] 启动 DOM 级视频渲染观察器...");

    function checkVideoElement(videoEl) {
      if (!videoEl || !state.isRunning) return;
      const rawUrl = videoEl.getAttribute("src") || videoEl.currentSrc || videoEl.src;
      const renderedUrl = (rawUrl || "").trim().replace(/&amp;/g, "&");
      if (!renderedUrl || !isValidFlowVideoUrl(renderedUrl)) return;
      const renderedId = mediaIdFromVideoUrl(renderedUrl);
      // 如果该视频属于已下载完成或初始历史快照，立即暂停其后台播放并静默跳过，彻底消除旧视频循环播放导致的卡顿
      if (downloadedUrlsSet.has(renderedUrl) || (renderedId && inFlightOrCompletedDownloads.has(`media:${renderedId}`))) {
        pauseVideoQuietly(videoEl);
        return;
      }
      if (renderedId) discoveredVideoUrlsById.set(renderedId, renderedUrl);
      let bound = findMediaBinding(renderedId);
      // 如果该任务视频已经下载完成或正在下载中，直接忽略，避免生命周期事件造成重复日志
      if (bound && (bound.task?.downloaded?.[bound.lineIndex] || bound.task?.downloadIds?.[bound.lineIndex] || bound.binding?.downloading || bound.binding?.downloadInitiated)) {
        pauseVideoQuietly(videoEl);
        return;
      }

      const isFlowProjectVideoUrl = /^https:\/\/flow-content\.google\/video\/[a-zA-Z0-9_-]+/i.test(renderedUrl) || /^https:\/\/flow\.google\.com\/asb\/[a-zA-Z0-9_-]+/i.test(renderedUrl);
      const inTile = isFlowProjectVideoUrl || !!(videoEl.closest("flow-video-tile") || videoEl.closest("flow-grid-tile-container") || videoEl.closest("[data-tile-id]"));

      // 核心救砖兜底：若网络 RPC 绑定的 UUID 与 DOM 实际视频直链 ID 不同 (如 /asb/ANqvLO...) 或 mediaIds 为空，
      // 只要当前任务尚未取得 readyIds 且 DOM 中新渲染出了提交前未见过的项目视频卡片，自动关联到当前任务！
      if (!bound && state.isRunning && renderedId && inTile && renderedUrl) {
        if (!isStaticShowcaseAsset(renderedUrl) && !wasVideoSeen(renderedUrl, videoEl)) {
          const activeTask = state.tasks[state.currentIndex];
          const activeBinding = activeTask?.mediaBindings?.[state.currentLineIndex];
          const isGenerating = activeTask?.status?.[state.currentLineIndex] === "generating" && !activeTask?.downloaded?.[state.currentLineIndex];

          if (isGenerating && activeBinding && (!activeBinding.readyIds || activeBinding.readyIds.length === 0)) {
            console.log(`[FlowUI] 🎯 [DOMWatcher] 识别到当前生成任务对应的新视频图块! 自动关联绑定: mediaId=${renderedId}, Row=${state.currentIndex}, Line=${state.currentLineIndex}`);
            activeBinding.mediaIds = Array.isArray(activeBinding.mediaIds) ? activeBinding.mediaIds : [];
            if (!activeBinding.mediaIds.includes(renderedId)) activeBinding.mediaIds.push(renderedId);
            if (!activeBinding.readyIds.includes(renderedId)) activeBinding.readyIds.push(renderedId);
            activeBinding.urls = activeBinding.urls || {};
            activeBinding.urls[renderedId] = renderedUrl;
            saveState();
            bound = { task: activeTask, binding: activeBinding, rowIndex: state.currentIndex, lineIndex: state.currentLineIndex };
          }
        }
      }

      if (bound && (videoEl.readyState >= 1 || videoEl.currentTime > 0 || isFlowProjectVideoUrl) && !videoEl.error && inTile) {
        console.log(`[FlowUI] [DOMWatcher] 视频元素已就绪 (readyState=${videoEl.readyState})，更新 readyId 并启动下载: renderedId=${renderedId}`);
        if (!bound.binding.readyIds.includes(renderedId)) bound.binding.readyIds.push(renderedId);
        bound.binding.urls = bound.binding.urls || {};
        bound.binding.urls[renderedId] = renderedUrl;
        triggerAutoDownload(renderedUrl, renderedId);
      }

      if (!bound && (renderedUrl.startsWith("http://") || renderedUrl.startsWith("https://"))) {
        if (!isStaticShowcaseAsset(renderedUrl) && !wasVideoSeen(renderedUrl, videoEl)) {
          const activeTask = state.tasks[state.currentIndex];
          const activeBinding = activeTask?.mediaBindings?.[state.currentLineIndex];
          const hasUnboundActiveWork = activeTask &&
            activeTask.status?.[state.currentLineIndex] === "generating" &&
            !activeTask.downloaded?.[state.currentLineIndex] &&
            !activeTask.downloadIds?.[state.currentLineIndex] &&
            (!activeBinding?.readyIds || activeBinding.readyIds.length === 0);
          if (hasUnboundActiveWork) {
            console.log("[FlowUI] DOM 观察器嗅探到新生成的视频元素:", renderedUrl.substring(0, 100));
            triggerAutoDownload(renderedUrl);
          }
        } else {
          pauseVideoQuietly(videoEl);
        }
      }
    }

    for (const eventName of ["loadedmetadata", "loadeddata"]) {
      document.addEventListener(eventName, event => {
        if (event.target?.tagName === "VIDEO" && state.isRunning) {
          checkVideoElement(event.target);
        }
      }, true);
    }
    // 监听 DOM 树中新增的 <video> 或新视频卡片（按需启停：仅在任务运行期间挂载观察器，闲置时断开零开销）
    let domObserverActive = false;
    let domFallbackInterval = null;
    const observer = new MutationObserver((mutations) => {
      if (!state.isRunning) return;
      for (const m of mutations) {
        if (m.addedNodes) {
          for (const node of m.addedNodes) {
            if (node.nodeType === Node.ELEMENT_NODE) {
              if (node.tagName === "VIDEO") {
                checkVideoElement(node);
              } else if (node.tagName === "FLOW-VIDEO-TILE" || (node.tagName === "IMG" && isVideoThumbnailImg(node))) {
                triggerTileHover(node);
              } else if (node.querySelector) {
                const v = node.querySelector("video");
                if (v) checkVideoElement(v);
                const tile = node.querySelector("flow-video-tile");
                if (tile) triggerTileHover(tile);
              }
            }
          }
        }
        if (m.type === "attributes" && m.target && m.target.tagName === "VIDEO") {
          checkVideoElement(m.target);
        }
      }
    });

    setDomWatcherActive = (active) => {
      const want = !!active;
      if (want) {
        if (!domObserverActive && (document.documentElement || document.body)) {
          observer.observe(document.documentElement || document.body, {
            childList: true,
            subtree: true,
            attributes: true,
            attributeFilter: ["src"]
          });
          domObserverActive = true;
        }
        if (!domFallbackInterval) {
          domFallbackInterval = setInterval(() => {
            if (!state.isRunning || batchPromise) return;
            const hasActiveWork = (state.activeTasksQueue && state.activeTasksQueue.length > 0) ||
                                  (state.tasks && state.tasks.some(t => t.status && t.status.some(s => s === "generating")));
            if (hasActiveWork) {
              document.querySelectorAll("flow-video-tile").forEach(triggerTileHover);
              document.querySelectorAll("flow-video-tile video, video").forEach(checkVideoElement);
            }
          }, 4000);
        }
      } else {
        if (domObserverActive) {
          observer.disconnect();
          domObserverActive = false;
        }
        if (domFallbackInterval) {
          clearInterval(domFallbackInterval);
          domFallbackInterval = null;
        }
      }
    };

    if (state.isRunning) setDomWatcherActive(true);
  }

  function setupEvents() {
    window.addEventListener("flow-task-media-bound", event => {
      const { submissionId, mediaIds, source } = event.detail || {};
      const process = window.currentProcess;
      console.log("[FlowUI] 📥 收到 flow-task-media-bound 事件:", { submissionId, mediaIds, source, currentProcessSubId: process?.submissionId, isRunning: state.isRunning });
      if (!state.isRunning) {
        console.warn("[FlowUI] [media-bound] 忽略: state.isRunning 为 false");
        return;
      }
      if (!process) {
        console.warn("[FlowUI] [media-bound] 忽略: window.currentProcess 为空");
        return;
      }
      if (process.submissionId !== submissionId) {
        console.warn(`[FlowUI] [media-bound] 忽略: submissionId 不匹配 (当前=${process.submissionId}, 事件=${submissionId})`);
        return;
      }
      const taskRow = state.tasks[process.rowIndex];
      const binding = taskRow?.mediaBindings?.[process.lineIndex];
      if (binding?.submissionId !== submissionId) {
        console.warn(`[FlowUI] [media-bound] 忽略: 存储的 binding.submissionId (${binding?.submissionId}) 与事件 (${submissionId}) 不匹配`);
        return;
      }
      if (taskRow?.downloaded?.[process.lineIndex] || taskRow?.downloadIds?.[process.lineIndex] || binding?.downloading) {
        console.log("[FlowUI] [media-bound] 忽略: 当前任务已在下载或已完成下载");
        return;
      }
      if (source === "poll" && Array.isArray(binding.mediaIds) && binding.mediaIds.length > 0) {
        return;
      }
      binding.mediaIds = [...new Set(mediaIds.filter(id => typeof id === "string" && /^[a-zA-Z0-9_-]+$/.test(id)))];
      console.log(`[FlowUI] ✅ [media-bound] 成功绑定媒体 ID 到任务: Row=${process.rowIndex}, Line=${process.lineIndex}, mediaIds=`, binding.mediaIds);
      saveState();
    });
    window.addEventListener("flow-task-binding-missing", event => {
      const process = window.currentProcess;
      console.log("[FlowUI] ℹ️ 收到 flow-task-binding-missing 提示 (保持 generating 状态继续通过轮询帧/DOM 认领):", event.detail);
      if (!state.isRunning || !process || process.submissionId !== event.detail?.submissionId) {
        return;
      }
    });
    window.addEventListener("flow-task-media-failed", event => {
      const { submissionId, mediaId, status, reason } = event.detail || {};
      const process = window.currentProcess;
      if (!state.isRunning || !process) return;
      const task = state.tasks[process.rowIndex];
      const binding = task?.mediaBindings?.[process.lineIndex];
      const boundIds = binding?.mediaIds || [];
      const matchesSub = submissionId && process.submissionId === submissionId;
      const matchesMedia = mediaId && boundIds.includes(mediaId);
      if (matchesSub || matchesMedia) {
        console.warn(`[FlowUI] 📥 收到 flow-task-media-failed 事件: submissionId=${submissionId}, mediaId=${mediaId}, status=${status}, reason=${reason}`);
        process.rpcFailure = {
          mediaId: mediaId || "",
          status: status || "FAILED",
          reason: String(reason || status || "RPC 返回失败"),
          at: Date.now()
        };
      }
    });
    window.addEventListener("flow-task-media-ready", async event => {
      const { mediaId, url } = event.detail || {};
      const cleanUrl = (url || "").trim().replace(/&amp;/g, "&");
      console.log(`[FlowUI] 📥 收到 flow-task-media-ready 事件: mediaId=${mediaId}, url=${cleanUrl.substring(0, 100)}`);
      if (!isValidFlowVideoUrl(cleanUrl)) {
        console.warn(`[FlowUI] [media-ready] 忽略未携带完整签名的视频 URL: ${cleanUrl}`);
        return;
      }
      const parsedId = mediaIdFromVideoUrl(cleanUrl);
      if (parsedId && parsedId !== mediaId) {
        console.warn(`[FlowUI] [media-ready] URL 解析出的 ID (${parsedId}) 与 mediaId (${mediaId}) 不一致! 忽略此事件`);
        return;
      }
      if (mediaId) discoveredVideoUrlsById.set(mediaId, cleanUrl);
      let match = findMediaBinding(mediaId);
      if (!match && state.isRunning && cleanUrl && !wasVideoSeen(cleanUrl) && !isStaticShowcaseAsset(cleanUrl)) {
        const activeTask = state.tasks[state.currentIndex];
        const activeBinding = activeTask?.mediaBindings?.[state.currentLineIndex];
        const isGenerating = activeTask?.status?.[state.currentLineIndex] === "generating" && !activeTask?.downloaded?.[state.currentLineIndex];
        if (isGenerating && activeBinding && (!activeBinding.mediaIds || activeBinding.mediaIds.length === 0)) {
          console.log(`[FlowUI] 🎯 [media-ready] 自动将新就绪视频 (mediaId=${mediaId}) 绑定到当前生成任务 Row=${state.currentIndex}, Line=${state.currentLineIndex}`);
          activeBinding.mediaIds = [mediaId];
          match = { task: activeTask, binding: activeBinding, rowIndex: state.currentIndex, lineIndex: state.currentLineIndex };
        }
      }
      if (!match) {
        console.log(`[FlowUI] [media-ready] 已缓存视频直链 (mediaId=${mediaId})，等待对应任务认领`);
        return;
      }
      console.log(`[FlowUI] 🎯 [media-ready] 匹配到行 Row=${match.rowIndex}, Line=${match.lineIndex}, 添加至 readyIds 并触发下载...`);
      if (!match.binding.readyIds.includes(mediaId)) match.binding.readyIds.push(mediaId);
      match.binding.urls = match.binding.urls || {};
      match.binding.urls[mediaId] = cleanUrl;
      await saveState();
      await triggerAutoDownload(cleanUrl, mediaId);
    });
    setupDomVideoWatcher();
  }

  // ----------------------------------------------------
  // 9. 辅助工具方法
  // ----------------------------------------------------
  // 已废除按换行符拆分多任务功能：保留同名兼容函数但始终返回单条完整提示词
  function splitTextToLines(text) {
    const raw = String(text || "").trim();
    return raw ? [raw] : [];
  }

  function calculateDuration(text) {
    const len = text.length;
    if (len <= state.settings.maxLetterFor4s) return 4;
    if (len <= state.settings.maxLetterFor6s) return 6;
    return 8;
  }

  function parsePreset(presetContent) {
    if (!presetContent) return { before: "", after: "" };
    const matches = [...presetContent.matchAll(/\n+/g)];
    if (matches.length === 0) return { before: presetContent, after: "" };
    const longest = matches.reduce((max, curr) => curr[0].length > max[0].length ? curr : max);
    const index = longest.index;
    return {
      before: presetContent.substring(0, index).trim(),
      after: presetContent.substring(index + longest[0].length).trim()
    };
  }

  function getProjectName() {
    if (isVidsPage()) {
      try {
        const titleInput = document.querySelector("input.docs-title-input");
        if (titleInput && titleInput.value && titleInput.value.trim()) return titleInput.value.trim();
        const titleLabel = document.querySelector("#docs-title-input-label-inner");
        if (titleLabel && titleLabel.textContent && titleLabel.textContent.trim()) return titleLabel.textContent.trim();
        const vidsMatch = location.pathname.match(/\/videos\/d\/([a-zA-Z0-9_-]+)/);
        if (vidsMatch) return vidsMatch[1];
      } catch (e) {}
      return "Vids_Project";
    }

    try {
      const inputEl = document.querySelector("flow-editable-text input.editable-text-input");
      if (inputEl && inputEl.value) return inputEl.value.trim();
    } catch (e) {}

    const el = document.querySelector("flow-editable-text");
    if (el && el.textContent.trim()) return el.textContent.trim();

    const match = location.pathname.match(/\/project\/([a-zA-Z0-9_-]+)/);
    if (match) return match[1];

    if (document.title) {
      const t = document.title.replace(/^\[FLOWCLOSE-[^\]]*\]\s*/, "").replace(/^📍+\s*/, "").replace(/^\[FC-[0-9A-Z]{4,8}[^\]]*\]\s*/, "").replace(/ - Google Flow.*/i, "").trim();
      if (t && !t.includes("Google Flow")) return t;
    }

    return "Flow_Project";
  }

  function sanitizePathName(name) {
    let cleaned = String(name || "")
      .replace(/[\x00-\x1f\\/:*?"<>|]/g, "_")
      .trim()
      .replace(/[.\s]+$/, "")
      .trim();
    if (/^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$/i.test(cleaned)) {
      cleaned = `_${cleaned}`;
    }
    return cleaned;
  }

  function delay(ms) {
    if (typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
      return window.__flowDelay(ms);
    }
    return new Promise(r => setTimeout(r, ms));
  }

  function extendArray(arr, size, fillValue) {
    const res = [...(arr || [])];
    while (res.length < size) res.push(fillValue);
    if (res.length > size) res.length = size;
    return res;
  }

  // 全局托管模式：桥接模块在运行托管批次时设置此回调，把每行状态变化实时上报给桌面软件
  let hostedStatusHook = null;
  let lastGeneratingSaveAt = 0;

  function updateLineStatus(rowIndex, lineIndex, status, message) {
    const task = state.tasks[rowIndex];
    if (task) {
      const prevStatus = task.status?.[lineIndex];
      const prevMsg = task.message?.[lineIndex];
      if (prevStatus === status && prevMsg === message) return;

      task.status[lineIndex] = status;
      task.message[lineIndex] = message;

      const isProgressTick = (prevStatus === "generating" && status === "generating");
      const now = Date.now();
      if (!isProgressTick || (now - lastGeneratingSaveAt >= 12000)) {
        lastGeneratingSaveAt = now;
        saveState();
      }

      // 仅当状态发生实质变化，或控制面板处于打开可见状态时，才更新表格单元格 DOM
      const isPanelVisible = !!(overlayEl && overlayEl.classList.contains("active"));
      if (!isProgressTick || isPanelVisible) {
        const rows = document.querySelectorAll("#flow-tasks-table tbody tr");
        if (rows && rows[rowIndex]) {
          renderTableStatusCell(rows[rowIndex], task, rowIndex);
        }
      }
      if (typeof hostedStatusHook === "function") {
        try { hostedStatusHook(rowIndex, lineIndex, status, message); } catch (_) {}
      }
    }
  }

  // ----------------------------------------------------
  // 9. 初始化与断点重载自启动运行（已移除极易误报的异常活动安全警报弹窗与倒计时逻辑）
  // ----------------------------------------------------
  let cachedExtVersion = "";
  function applyExtVersionBadge(ver) {
    if (ver) cachedExtVersion = String(ver).trim().replace(/^v/i, "");
    if (!cachedExtVersion) return;
    const badge = document.getElementById("flow-ext-version-badge");
    if (badge) {
      const nextTxt = `v${cachedExtVersion}`;
      if (badge.textContent !== nextTxt) badge.textContent = nextTxt;
      if (badge.style.display !== "inline-block") badge.style.display = "inline-block";
    }
  }

  async function init() {
    console.log("[FlowUI] DOMContentLoaded 触发，开始正式初始化 init()...");
    createUI();
    applyExtVersionBadge();
    if (isVidsPage()) {
      // 由 FlowCue 托管启动的 Vids 页面（携带 fc_pid）：打开后自动监听并叉掉欢迎弹窗，避免阻塞后续点击
      let isFlowCueVidsLaunch = false;
      try {
        isFlowCueVidsLaunch = location.hash.includes("fc_pid=") || !!sessionStorage.getItem("__flowcue_launch_pid");
      } catch (_) {}
      if (isFlowCueVidsLaunch) {
        let tries = 0;
        const autoDismissTimer = setInterval(async () => {
          tries++;
          if (findVidsWelcomeDialog()) {
            clearInterval(autoDismissTimer);
            await dismissVidsWelcomeDialog({ maxAttempts: 5 });
          } else if (tries >= 20) {
            clearInterval(autoDismissTimer);
          }
        }, 800);
      }
    }
    sendToExtension("getBgVersion", { checkDiskUpdate: !state.isRunning && !batchPromise }).then(r => {
      if (r && r.ext_version) applyExtVersionBadge(r.ext_version);
    }).catch(() => {});

    // 如果之前在 document_start 时挂在 documentElement 上，全部移入正式的 document.body
    if (document.body) {
      for (const el of [
        fabEl || document.getElementById("flow-batch-fab"),
        overlayEl || document.getElementById("flow-batch-overlay"),
        importDialogEl || document.getElementById("flow-import-dialog"),
        document.getElementById("flow-batch-toast")
      ]) {
        if (el && el.parentNode !== document.body) {
          document.body.appendChild(el);
        }
      }
    }

    setupEvents();

    // 拍摄页面已有展示视频与视频缩略图基线快照：把页面初始自带的样例或历史视频全部登记为已存在，严防误下载
    function snapshotExistingVideos() {
      snapshotCurrentDomMedia();
      console.log(`[FlowUI] 拍摄初始视频及缩略图快照完成，当前已登记 ${downloadedUrlsSet.size} 条媒体标识`);
    }
    snapshotExistingVideos();
    window.addEventListener("load", () => snapshotExistingVideos());

    // 启动单页应用保活检查：防止 Google Flow 路由二次重绘冲掉挂载在 body 上的 FAB（后台闲置标签页跳过轮询）
    setInterval(() => {
      const hidden = typeof window.__flowNativeIsHidden === "function" ? window.__flowNativeIsHidden() : !!document.hidden;
      if (hidden && !state.isRunning && document.getElementById("flow-batch-fab")) return;
      createUI();
      applyExtVersionBadge();
    }, 5000);

    // 加载先前保存的状态（重新打开浏览器或刷新界面时，绝不自动启动未完成的任务，Flow 与 Vids 均保持停止待命）
    await loadState();
    state.isRunning = false;
  }

  // 多时机激进挂载：保证在任何阶段都能立即渲染悬浮按钮
  try {
    createUI();
  } catch (e) {
    console.warn("[FlowUI] 首次即时挂载暂缓:", e);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
  window.addEventListener("load", () => createUI());

  console.log("%c[FlowUI] 界面控制器加载完毕！", "background: #8b5cf6; color: white; padding: 2px 6px; border-radius: 4px;");

  // ====================================================================
  // 轻量账号桥接 (用于桌面软件的「全局托管模式」通信)
  // - 支持 Google Flow 与 Google Vids (docs.google.com/videos/*)
  // - 只保持一个 WebSocket 连接，不做任何定时 DOM 读取
  // ====================================================================
  (function initAccountBridge() {
    const host = location.hostname;
    if (!(host.endsWith("labs.google") || host.endsWith("flow.google.com") || isVidsPage())) return;
    if (window.__flowAccountBridgeLoaded) return;
    window.__flowAccountBridgeLoaded = true;

    // 针对多开指纹浏览器（比特、AdsPower、MoreLogin 等）本地代理可能劫持 127.0.0.1 的情况，
    // 提供 IPv4 / localhost / IPv6 [::1] 及多端口 (18188, 8000, 8765) 自动轮询与 FlowCue 双向握手校验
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
    let preferredIdx = 0;
    try {
      const saved = parseInt(localStorage.getItem("flowcue_ws_ep") || "0", 10);
      if (!isNaN(saved) && saved >= 0 && saved < WS_ENDPOINTS.length) preferredIdx = saved;
    } catch (_) {}
    let endpointIdx = preferredIdx;
    // 休眠探测间隔：软件未点击「开始识别」时，插件每隔这么久只做一次极轻量的连接尝试，
    // 不读 DOM、不改标题、不发心跳，对页面性能几乎零影响（手动模式完全不受干扰）
    const DORMANT_PROBE_MS = 5000;
    const clientId = "flow_ext_" + Math.random().toString(36).substring(2, 9);
    let socket = null;
    let handshakeVerified = false;
    let connectTimer = null;
    let handshakeTimer = null;
    let reconnectTimer = null;
    let sessionWorkingMode = "";
    let retryDelay = 2000;
    const MAX_RETRY = 8000;
    let cachedPoints = null;
    let cachedEmail = "";
    let lastProbeAt = 0;
    let probing = null;
    let dormantProbeRound = 0;
    let lastAttemptAt = 0;
    const isTabHidden = () => {
      try {
        return typeof window.__flowNativeIsHidden === "function"
          ? window.__flowNativeIsHidden()
          : !!document.hidden;
      } catch (_) {
        return false;
      }
    };
    function nextDormantDelay() {
      const hidden = isTabHidden();
      if (refusedStreak <= 2) return DORMANT_PROBE_MS;
      if (refusedStreak <= 5) return hidden ? 12000 : 8000;
      return hidden ? 20000 : 12000;
    }

    const log = (...a) => console.log("[FlowAccount]", ...a);
    const sleep = (ms) => delay(ms);
    const EMAIL_RE = /([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})/;

    // ===== 浏览器唯一身份（由插件后台生成并永久保存在本浏览器配置中）=====
    const FC_PID_STORAGE_KEY = "__flowcue_launch_pid";
    function captureLaunchProfileId() {
      let pid = "";
      try {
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
            try { sessionStorage.setItem(FC_PID_STORAGE_KEY, pid); } catch (_) {}
            try {
              const newHash = kept.length ? ("#" + kept.join("&")) : "";
              history.replaceState(history.state, "", location.pathname + location.search + newHash);
            } catch (_) {}
          }
        }
      } catch (_) {}
      if (!pid) {
        try { pid = String(sessionStorage.getItem(FC_PID_STORAGE_KEY) || "").trim(); } catch (_) {}
      }
      return pid;
    }
    const launchProfileId = captureLaunchProfileId();
    function cleanCurrentUrl() {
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

    let identity = { instance_id: "", instance_name: "", browser_session: "" };
    let identityLoading = null;
    async function loadIdentity() {
      if (identity.instance_id) return identity;
      if (identityLoading) return identityLoading;
      identityLoading = (async () => {
        try {
          for (let i = 0; i < 2 && !identity.instance_id; i++) {
            const r = await Promise.race([sendToExtension("getInstanceInfo", {}), sleep(1500).then(() => null)]);
            if (r && r.instance_id) {
              identity = { instance_id: r.instance_id, instance_name: r.instance_name || "", browser_session: r.browser_session || "" };
              break;
            }
            if (i === 0) await sleep(400);
          }
          if (identity.instance_id) log("本浏览器唯一 ID:", identity.instance_id, identity.instance_name || "");
          else log("⚠️ 未能获取浏览器唯一 ID（插件后台可能未更新，请在扩展管理页刷新插件）");
          applyTitleBadge();
          return identity;
        } finally {
          identityLoading = null;
        }
      })();
      return identityLoading;
    }
    function identityFields() {
      const f = { instance_id: identity.instance_id, instance_name: identity.instance_name, browser_session: identity.browser_session };
      if (launchProfileId) f.launch_profile_id = launchProfileId;
      return f;
    }

    // 在窗口标题前加上 [FC-XXXXX 名称]，多开 100+ 个浏览器时可在任务栏 / Alt+Tab 中直接看到是哪一个
    const TITLE_BADGE_RE = /^\[FC-[0-9A-Z]{4,8}[^\]]*\]\s*/;
    const CLOSE_MARK_RE = /^\[FLOWCLOSE-[^\]]*\]\s*/;
    let locateFlashUntil = 0;
    let badgeTimer = null;
    let bridgeActive = false;  // 仅在桌面软件「开始识别」并握手成功后才为 true
    function applyTitleBadge() {
      if (!bridgeActive || !identity.instance_id) return;
      try {
        const cur = document.title || "";
        const closeMark = (cur.match(CLOSE_MARK_RE) || [""])[0];
        let rest = cur.replace(CLOSE_MARK_RE, "");
        // 循环剥离所有前置定位图钉与 [FC-XXXXX] 徽章，彻底杜绝 [FC-XXXXX] 📍 [FC-XXXXX] 叠加
        let prevRest = "";
        while (rest !== prevRest) {
          prevRest = rest;
          rest = rest.replace(/^\s*(?:📍+|\[FC-[0-9A-Z]{4,8}[^\]]*\])\s*/, "");
        }
        const pin = Date.now() < locateFlashUntil ? "📍📍📍 " : "";
        const badge = `[${identity.instance_id}${identity.instance_name ? " " + identity.instance_name : ""}] `;
        const want = closeMark + pin + badge + rest;
        if (cur !== want) document.title = want;
      } catch (_) {}
    }
    function startBadge() {
      applyTitleBadge();
      if (!badgeTimer) badgeTimer = setInterval(applyTitleBadge, 10000);
    }
    function stopBadge() {
      if (badgeTimer) { clearInterval(badgeTimer); badgeTimer = null; }
      try {
        const cur = document.title || "";
        let cleaned = cur;
        let prev = "";
        while (cleaned !== prev) {
          prev = cleaned;
          cleaned = cleaned.replace(/^\s*(?:📍+|\[FC-[0-9A-Z]{4,8}[^\]]*\])\s*/, "");
        }
        if (cleaned !== cur) document.title = cleaned;
      } catch (_) {}
    }

    // 在页面上显示醒目的定位横幅
    function showLocateBanner(seconds) {
      try {
        const old = document.getElementById("flowcue-locate-banner");
        if (old) old.remove();
        const el = document.createElement("div");
        el.id = "flowcue-locate-banner";
        el.style.cssText = "position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:22px 10px;text-align:center;" +
          "font:bold 28px/1.4 system-ui,sans-serif;color:#fff;background:linear-gradient(90deg,#dc2626,#f59e0b,#dc2626);" +
          "box-shadow:0 6px 30px rgba(0,0,0,.6);pointer-events:none;";
        el.textContent = `📍 FlowCue 正在定位这个浏览器：${identity.instance_id}${identity.instance_name ? "（" + identity.instance_name + "）" : ""}${cachedEmail ? "  ·  " + cachedEmail : ""}`;
        (document.body || document.documentElement).appendChild(el);
        let on = true;
        const iv = setInterval(() => { on = !on; el.style.opacity = on ? "1" : "0.55"; }, 400);
        setTimeout(() => { clearInterval(iv); el.remove(); }, seconds * 1000);
      } catch (_) {}
    }

    // 精确提取邮箱：
    //   旧做法对整块 textContent 做正则，显示名与邮箱紧挨在一起时会把名字拼进邮箱（多字母），
    //   或卡片被截断时少字母。现改为：优先找「整段文本恰好就是一个邮箱」的元素，其次找「(邮箱)」格式。
    const EXACT_EMAIL_RE = /^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)*\.[a-zA-Z]{2,}$/;
    function exactEmailIn(root) {
      if (!root) return "";
      try {
        const nodes = root.querySelectorAll("*");
        for (const el of nodes) {
          if (el.children.length) continue;
          const t = (el.textContent || "").trim();
          if (t.length <= 254 && EXACT_EMAIL_RE.test(t)) return t.toLowerCase();
        }
      } catch (_) {}
      return "";
    }
    function emailFromAttr(raw) {
      if (!raw) return "";
      const paren = raw.match(/[(（<]\s*([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})\s*[)）>]/);
      if (paren) return paren[1].toLowerCase();
      // 邮箱前后必须是空白/冒号/行首尾，避免把显示名拼进来
      const iso = raw.match(/(?:^|[\s:：,，])([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})(?=$|[\s,，)）])/);
      return iso ? iso[1].toLowerCase() : "";
    }

    function readEmailCheap() {
      if (cachedEmail) return cachedEmail;
      try {
        // Google Vids 页面在 head meta[name="og-profile-acct"] 中直接带有登录邮箱
        const metaAcct = document.querySelector('meta[name="og-profile-acct"]');
        if (metaAcct && metaAcct.content) {
          const m = metaAcct.content.trim().match(EXACT_EMAIL_RE) ? metaAcct.content.trim() : emailFromAttr(metaAcct.content);
          if (m) return (cachedEmail = m.toLowerCase());
        }
        const panel = document.querySelector("flow-account-panel, .flow-account-panel-overlay, .cdk-overlay-pane");
        const exact = exactEmailIn(panel);
        if (exact) return (cachedEmail = exact);
        const els = document.querySelectorAll("[aria-label*='@'], [title*='@'], [data-email*='@']");
        for (const el of els) {
          const de = (el.getAttribute("data-email") || "").trim();
          if (EXACT_EMAIL_RE.test(de)) return (cachedEmail = de.toLowerCase());
          const m = emailFromAttr(el.getAttribute("aria-label") || el.getAttribute("title") || "");
          if (m) return (cachedEmail = m);
        }
        // 最后兜底（不缓存，后续精确读取到时会覆盖）
        if (panel) {
          const loose = (panel.textContent || "").match(EMAIL_RE);
          if (loose) return loose[1].toLowerCase();
        }
      } catch (e) {}
      return "";
    }

    function parseCreditNumber(str) {
      if (!str) return null;
      const clean = String(str).replace(/,/g, "");
      const m = clean.match(/(\d+)/);
      if (!m) return null;
      const n = parseInt(m[1], 10);
      return (!isNaN(n) && n >= 0 && n < 1000000) ? n : null;
    }

    function readPointsFromDom() {
      if (isVidsPage()) return 9999; // Google Vids 无 50 积分限制
      try {
        const span = document.querySelector("span.credits-count, [class*='credits-count']");
        if (span) {
          const n = parseCreditNumber(span.textContent);
          if (n !== null) return n;
        }
        const link = document.querySelector("a.credits-link, a[href*='flow_ai_credits_page'], a[href*='credits']");
        if (link) {
          const n = parseCreditNumber(link.textContent);
          if (n !== null) return n;
        }
        const containers = document.querySelectorAll("flow-account-panel, .flow-account-panel-overlay, .cdk-overlay-pane");
        for (const panel of containers) {
          // 严禁把设置弹窗里的「生成将消耗 10 个点数」(flow-credit-cost-label) 误读为账号剩余积分！
          if (panel.matches?.("flow-prompt-box-settings, .settings-content-overlay") || panel.querySelector?.("flow-prompt-box-settings, .settings-content-overlay")) {
            continue;
          }
          for (const el of panel.querySelectorAll("span, div, a, p, button")) {
            if (el.children.length > 3) continue;
            if (el.closest?.("flow-prompt-box-settings, .settings-content-overlay, flow-credit-cost-label, .settings-credit-cost, .credit-cost-label")) continue;
            const t = (el.textContent || "").trim();
            if (!t) continue;
            if (/生成将消耗|生成將消耗|will\s+use|cost/i.test(t)) continue;
            if (t.includes("点数") || t.includes("點數") || t.includes("积分") || t.includes("積分") || /credits|points|ai\s*credits/i.test(t) || /\b[\d,]+\s*點\b/.test(t)) {
              let n = parseCreditNumber(t);
              if (n !== null) return n;
              // 兼容英文/窄窗口下文字与数字分属相邻兄弟节点的情况 (例如 <span>AI Credits</span><span>1,000</span>)
              if (el.parentElement && !/生成将消耗|生成將消耗|will\s+use|cost/i.test(el.parentElement.textContent || "")) {
                n = parseCreditNumber(el.parentElement.textContent);
                if (n !== null) return n;
              }
            }
          }
        }
      } catch (e) {}
      return null;
    }

    async function doProbe(opts = {}) {
      const force = !!(opts && opts.force);
      const expectChangeFrom = (opts && opts.expectChangeFrom != null && Number.isFinite(Number(opts.expectChangeFrom)))
        ? Number(opts.expectChangeFrom)
        : null;
      const settleWaitMs = Math.max(0, Math.min(5000, Number(opts && opts.settleWaitMs) || 0));

      if (isVidsPage()) {
        readEmailCheap();
        return 9999; // Google Vids 无积分上限限制
      }
      if (force && settleWaitMs > 0) {
        await sleep(settleWaitMs);
      }

      const closeAccountPanel = async () => {
        const panelOpen = document.querySelector("flow-account-panel, .flow-account-panel-overlay");
        if (!panelOpen) return false;
        const closer = document.querySelector("flow-account-panel button.close-button") ||
                       document.querySelector(".cdk-overlay-backdrop");
        if (closer) closer.click();
        else document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        await sleep(220);
        return true;
      };

      const findAvatarBtn = () => (
        document.querySelector('div.header-user-button[role="button"]') ||
        document.querySelector("div.header-user-button") ||
        document.querySelector('[aria-label="账号详情"], [aria-label="帳戶詳細資料"], [aria-label*="账号"], [aria-label*="帳戶"], [aria-label*="帳號"], [aria-label*="Account" i], [aria-label*="Google Account" i], [aria-label*="profile" i]') ||
        document.querySelector('flow-header-user-icon [role="button"], flow-header-user-icon button, flow-header-user-icon img.avatar')
      );

      // 非强刷模式下，菜单已打开时直接读；强刷模式必须重开账号面板触发 Flow 重新拉取最新余额，避免读到旧缓存 DOM
      if (!force) {
        let pts = readPointsFromDom();
        if (pts !== null) { readEmailCheap(); return pts; }
      } else {
        await closeAccountPanel();
      }

      let avatarBtn = findAvatarBtn();
      // 慢加载页面头像按钮可能尚未挂载，短暂等待最多 1.8 秒（非强刷期间也可尝试直接读 DOM 积分）
      for (let w = 0; w < 6 && !avatarBtn; w++) {
        await sleep(300);
        if (!force) {
          const quickPts = readPointsFromDom();
          if (quickPts !== null) { readEmailCheap(); return quickPts; }
        }
        avatarBtn = findAvatarBtn();
      }
      if (!avatarBtn) {
        if (force) {
          const fallbackPts = readPointsFromDom();
          if (fallbackPts !== null) { readEmailCheap(); return fallbackPts; }
        }
        log("未找到头像按钮（页面仍在加载）");
        return null;
      }

      avatarBtn.click();
      // 等待菜单渲染并获取最新余额；强刷且与旧余额相同时额外观察 ~1.8s，确保捕获 Flow 异步刷新的扣分/退款结果
      let pts = null;
      let firstPtsAt = 0;
      const maxSteps = force ? 14 : 10;
      for (let i = 0; i < maxSteps; i++) {
        await sleep(300);
        const curPts = readPointsFromDom();
        if (curPts !== null) {
          pts = curPts;
          if (!firstPtsAt) firstPtsAt = Date.now();
          if (!force) break;
          if (expectChangeFrom === null || curPts !== expectChangeFrom) break;
          if (Date.now() - firstPtsAt >= 1800) break;
        }
      }
      const panel = document.querySelector("flow-account-panel, .flow-account-panel-overlay, .cdk-overlay-pane");
      if (panel) {
        const exact = exactEmailIn(panel);
        if (exact) cachedEmail = exact;
      }
      // 关闭菜单
      await sleep(100);
      const closer = document.querySelector("flow-account-panel button.close-button") ||
                     document.querySelector(".cdk-overlay-backdrop");
      if (closer) closer.click();
      else document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      return pts;
    }

    try {
      window.__flowCueGetCachedPoints = () => (cachedPoints !== null && Number.isFinite(Number(cachedPoints))) ? Number(cachedPoints) : null;
    } catch (_) {}

    async function probePoints(opts = {}) {
      const force = !!(opts && opts.force);
      // 非强刷时，3 秒内重复请求直接返回缓存，避免频繁点击；强刷模式强制绕过缓存重新向 Flow 面板读取最新积分
      if (!force && Date.now() - lastProbeAt < 3000 && cachedPoints !== null) return cachedPoints;
      if (probing) {
        if (!force) return probing;
        try { await probing; } catch (_) {}
      }
      probing = (async () => {
        try {
          const pts = await doProbe(opts);
          if (pts !== null) cachedPoints = pts;
          lastProbeAt = Date.now();
          log(force ? "强制刷新最新积分:" : "积分:", cachedPoints, "账号:", cachedEmail || readEmailCheap());
          return cachedPoints;
        } catch (e) {
          log("读取积分失败", e);
          return cachedPoints;
        } finally {
          probing = null;
        }
      })();
      return probing;
    }

    function countMediaTiles() {
      const main = document.querySelector("main") || document.body;
      const excludeSel = "#flow-batch-overlay, #flow-import-dialog, header, nav, flow-header, .base-prompt-box, flow-prompt-box, .cdk-overlay-container";
      const imgs = Array.from(main.querySelectorAll("img")).filter(i => {
        if (i.closest(excludeSel)) return false;
        const r = i.getBoundingClientRect();
        return r.width > 60 && r.height > 60;
      });
      const vids = Array.from(main.querySelectorAll("video")).filter(v => !v.closest(excludeSel));
      const tileSel = "flow-grid-tile-container, flow-image-tile, flow-video-tile, flow-error-tile, flow-media-tile";
      const tiles = Array.from(main.querySelectorAll(tileSel)).filter(el => {
        if (el.closest(excludeSel)) return false;
        // 避免把外层容器与其子 tile 重复计数
        if (el.parentElement && el.parentElement.closest(tileSel)) return false;
        return true;
      });
      return Math.max(imgs.length + vids.length, tiles.length);
    }

    function fireKey(type, key, code, keyCode, ctrl) {
      const ev = new KeyboardEvent(type, { key, code, ctrlKey: !!ctrl, bubbles: true, cancelable: true, composed: true, view: window });
      try {
        Object.defineProperty(ev, "keyCode", { get: () => keyCode });
        Object.defineProperty(ev, "which", { get: () => keyCode });
      } catch (e) {}
      document.body.dispatchEvent(ev);
    }

    function findConfirmDeleteButton() {
      const btns = Array.from(document.querySelectorAll(
        "[role='dialog'] button, mat-dialog-container button, .cdk-overlay-pane button, [role='alertdialog'] button"));
      return btns.find(b => {
        const t = (b.textContent || "").trim();
        return b.offsetParent && /^(删除|刪除|永久删除|永久刪除|移至回收站|移到回收站|移至垃圾桶|移到垃圾桶|确定|確定|确认|確認|Delete|Move to trash|Confirm)/i.test(t);
      });
    }

    // Ctrl+A 全选后，如 Delete 热键未直接触发删除，尝试点击页面多选浮动工具栏上的「删除」按钮
    function findSelectionDeleteButton() {
      const excludeSel = "#flow-batch-overlay, #flow-import-dialog, .base-prompt-box, flow-prompt-box, header, nav, flow-header";
      const btns = Array.from(document.querySelectorAll("button")).filter(b => {
        if (b.disabled || b.hasAttribute?.("disabled") || b.closest(excludeSel)) return false;
        if (!_isFlowElementShown(b)) return false;
        const aria = (b.getAttribute?.("aria-label") || "").trim();
        const title = (b.getAttribute?.("title") || "").trim();
        const txt = (b.textContent || "").trim();
        const icons = Array.from(b.querySelectorAll("mat-icon, .google-symbols")).map(ic => (ic.textContent || "").trim());
        const combined = [aria, title, txt].join(" ");
        if (/(取消|关闭|關閉|cancel|close|智能体|智慧體|agent|设置|設定|settings)/i.test(combined)) return false;
        if (icons.some(ic => /^(delete|delete_outline|delete_forever|trash)$/i.test(ic))) return true;
        if (/^(删除|刪除|永久删除|永久刪除|移除|移至回收站|移到回收站|移至垃圾桶|Delete|Remove|Move to trash)$/i.test(txt)) return true;
        if (/(删除|刪除|移至回收站|移到回收站|移至垃圾桶|\bdelete\b|\bmove to trash\b)/i.test(aria + " " + title)) return true;
        return false;
      });
      return btns[0] || null;
    }

    function isFlowWorkspaceReady() {
      try {
        if (document.querySelector(".base-prompt-box, flow-prompt-box, flow-rich-text-editor div.ProseMirror, div.ProseMirror[contenteditable='true'], flow-add-menu")) {
          return true;
        }
        if (countMediaTiles() > 0) return true;
        const projPage = document.querySelector("flow-project-page");
        if (projPage && (projPage.querySelector("button") || projPage.querySelector("[role='textbox']"))) {
          return true;
        }
      } catch (_) {}
      return false;
    }

    async function clearFlowMedia({ waitForRenderMs = 0, pageReadyTimeoutMs = 0 } = {}) {
      // 安全护栏：「清空 Flow 媒体」只允许作用于 Flow 项目页，绝不清理 Google Vids 页面的媒体
      if (isVidsPage()) {
        log("🛡️ 当前为 Google Vids 页面，已跳过「清空 Flow 媒体」（Vids 媒体不受影响）");
        return {
          success: true,
          skipped: true,
          platform: "vids",
          note: "Google Vids 页面，已跳过（不清理 Vids 媒体）",
          before: 0,
          after: 0,
          confirmed: false,
          agentWasOn: false,
          agentClosed: false,
        };
      }
      const stageStart = Date.now();
      const budgetMs = Math.max(0, Number(pageReadyTimeoutMs) || 0);
      const stageDeadline = budgetMs > 0 ? (stageStart + budgetMs) : 0;
      const stageRemaining = (fallbackMs) => stageDeadline > 0 ? Math.max(0, stageDeadline - Date.now()) : fallbackMs;

      // 阶段 1a：若页面仍在加载中，耐心等待 Flow 主工作区挂载完成（已加载则 0ms 立即进入下一步；最长等待 pageReadyTimeoutMs = 30s）
      if (stageDeadline > 0 && !isFlowWorkspaceReady()) {
        log(`⏳ 等待 Flow 主页面加载完成（最长 ${Math.round(budgetMs / 1000)}s，就绪后立即执行清理）...`);
        while (!isFlowWorkspaceReady() && Date.now() < stageDeadline) {
          await sleep(300);
        }
        if (!isFlowWorkspaceReady()) {
          const sec = Math.round(budgetMs / 1000);
          log(`⏱️ Flow 页面加载超时（超过 ${sec} 秒仍未挂载主界面）`);
          return {
            success: false,
            timedOut: true,
            before: 0,
            after: 0,
            confirmed: false,
            agentWasOn: false,
            agentClosed: false,
            error: `Flow 页面加载超时（超过 ${sec} 秒）`,
          };
        }
      }

      // 第一步：若浏览器打开时处于「Flow 智能体」模式，先自动关闭智能体回到常规媒体网格与生成界面
      let agentInfo = { wasOn: false, closed: false };
      try {
        const agentMaxWait = Math.min(4500, stageRemaining(4500));
        const agentProbeWait = Math.min(waitForRenderMs > 0 ? 1200 : 0, stageRemaining(1200));
        if (agentMaxWait > 0) {
          agentInfo = await ensureFlowAgentModeOff({ maxWaitMs: agentMaxWait, probeWaitMs: agentProbeWait });
        }
      } catch (_) {}

      // 关闭插件面板，避免焦点在面板/输入框里（否则 Ctrl+A 会选中文字）
      try { if (typeof closePanel === "function") closePanel(); } catch (e) {}
      try { if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur(); } catch (e) {}
      // 若当前有残留非删除弹层遮挡，先轻按一次 Escape 释放键盘快捷键监听
      try {
        if (document.querySelector(".cdk-overlay-pane") && !findConfirmDeleteButton()) {
          fireKey("keydown", "Escape", "Escape", 27, false);
          fireKey("keyup", "Escape", "Escape", 27, false);
        }
      } catch (_) {}
      try { window.focus(); } catch (_) {}
      await sleep(250);

      let before = countMediaTiles();
      if (before === 0 && waitForRenderMs > 0) {
        try { scrollFlowGridToTop(); } catch (_) {}
        const renderWait = Math.min(Math.max(0, Number(waitForRenderMs) || 0), stageRemaining(waitForRenderMs));
        const waitDeadline = Date.now() + renderWait;
        while (before === 0 && Date.now() < waitDeadline) {
          await sleep(250);
          before = countMediaTiles();
        }
      }
      if (before === 0) {
        try { clearProjectUploadRegistry(); } catch (_) {}
        return {
          success: true,
          before: 0,
          after: 0,
          confirmed: false,
          note: "当前页面没有媒体",
          agentWasOn: !!agentInfo?.wasOn,
          agentClosed: !!agentInfo?.closed,
        };
      }

      let confirmed = false;
      let after = before;
      for (let attempt = 0; attempt < 2 && after > 0; attempt++) {
        if (stageDeadline > 0 && Date.now() >= stageDeadline) break;
        const prevCount = after;
        try {
          if (document.activeElement && document.activeElement !== document.body) {
            document.activeElement.blur();
          }
          window.focus();
        } catch (_) {}
        await sleep(150);

        // Ctrl+A 全选页面媒体
        fireKey("keydown", "a", "KeyA", 65, true);
        fireKey("keyup", "a", "KeyA", 65, true);
        await sleep(750);

        // 先尝试 Delete 键删除
        fireKey("keydown", "Delete", "Delete", 46, false);
        fireKey("keyup", "Delete", "Delete", 46, false);

        // 若弹出确认框，自动点击确认
        let roundConfirmed = false;
        for (let i = 0; i < 8; i++) {
          await sleep(250);
          const b = findConfirmDeleteButton();
          if (b) { b.click(); roundConfirmed = true; confirmed = true; break; }
        }

        // 若 Delete 键未弹出确认框且媒体数尚未减少，尝试点击多选工具栏的「删除」按钮
        if (!roundConfirmed && countMediaTiles() >= prevCount) {
          const delBtn = findSelectionDeleteButton();
          if (delBtn) {
            log("Ctrl+A 后点击多选工具栏删除按钮...");
            try { delBtn.click(); } catch (_) {}
            for (let i = 0; i < 8; i++) {
              await sleep(250);
              const b = findConfirmDeleteButton();
              if (b) { b.click(); roundConfirmed = true; confirmed = true; break; }
            }
          }
        }

        // 等待媒体消失
        after = countMediaTiles();
        let stableAfterDrop = 0;
        for (let i = 0; i < 14 && after > 0; i++) {
          await sleep(350);
          const cur = countMediaTiles();
          if (cur === after && cur < prevCount) {
            stableAfterDrop += 1;
            if (stableAfterDrop >= 3) break;
          } else {
            stableAfterDrop = 0;
          }
          after = cur;
        }
        if (after > 0 && attempt === 0) {
          try { scrollFlowGridToTop(); } catch (_) {}
          await sleep(350);
        }
      }

      log(`清空媒体: 删除前 ${before} 个, 删除后 ${after} 个, 确认框=${confirmed}, 关闭智能体=${!!agentInfo?.wasOn}->${!!agentInfo?.closed}`);
      if (after === 0 || after < before) {
        try { clearProjectUploadRegistry(); } catch (_) {}
      }
      return {
        success: after === 0 || after < before,
        before,
        after,
        confirmed,
        agentWasOn: !!agentInfo?.wasOn,
        agentClosed: !!agentInfo?.closed,
        error: after >= before ? "模拟 Ctrl+A / Delete 未生效" : "",
      };
    }

    const pendingLocalImageReads = new Map();
    const pendingFlowDownloads = new Map();
    const pendingFlowChunks = new Map();
    isDesktopWsConnected = () => !!(socket && socket.readyState === 1 && bridgeActive);

    desktopLocalImageReader = (localPath, timeoutMs = 8000) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) {
        resolve(null);
        return;
      }
      const reqId = "img_" + Math.random().toString(36).substring(2, 10) + "_" + Date.now().toString(36);
      const timer = setTimeout(() => {
        pendingLocalImageReads.delete(reqId);
        resolve(null);
      }, timeoutMs);
      pendingLocalImageReads.set(reqId, (resp) => {
        clearTimeout(timer);
        pendingLocalImageReads.delete(reqId);
        resolve(resp);
      });
      send({ action: "read_local_image", request_id: reqId, path: localPath });
    });

    desktopFlowDownload = (url, targetPath, timeoutMs = 90000) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) {
        resolve({ success: false, error: "桌面端 WebSocket 未连接" });
        return;
      }
      const reqId = "fdl_" + Math.random().toString(36).substring(2, 10) + "_" + Date.now().toString(36);
      const timer = setTimeout(() => {
        pendingFlowDownloads.delete(reqId);
        resolve({ success: false, need_browser_fetch: true, error: "桌面直链下载超时" });
      }, timeoutMs);
      pendingFlowDownloads.set(reqId, (resp) => {
        clearTimeout(timer);
        pendingFlowDownloads.delete(reqId);
        resolve(resp || { success: false, error: "空响应" });
      });
      send({ type: "flow_desktop_download", request_id: reqId, url, target_path: targetPath });
    });

    desktopFlowVideoChunk = (payload, timeoutMs = 30000) => new Promise((resolve) => {
      if (!socket || socket.readyState !== 1) {
        resolve({ success: false, error: "桌面端 WebSocket 未连接" });
        return;
      }
      const reqId = "fchk_" + Math.random().toString(36).substring(2, 10) + "_" + Date.now().toString(36);
      const timer = setTimeout(() => {
        pendingFlowChunks.delete(reqId);
        resolve({ success: false, error: "桌面分片写入超时" });
      }, timeoutMs);
      pendingFlowChunks.set(reqId, (resp) => {
        clearTimeout(timer);
        pendingFlowChunks.delete(reqId);
        resolve(resp || { success: false, error: "空响应" });
      });
      send({ type: "flow_video_chunk", request_id: reqId, ...payload });
    });

    function send(obj) {
      try {
        if (socket && socket.readyState === 1) {
          if (obj && typeof obj === "object") {
            if (identity.instance_id && !obj.instance_id) Object.assign(obj, identityFields());
            else if (launchProfileId && !obj.launch_profile_id) obj.launch_profile_id = launchProfileId;
          }
          socket.send(JSON.stringify(obj));
        }
      } catch (e) {}
    }

    function confirmHandshake(wsUrl) {
      if (handshakeVerified) return;
      handshakeVerified = true;
      if (connectTimer) {
        clearTimeout(connectTimer);
        connectTimer = null;
      }
      if (handshakeTimer) {
        clearTimeout(handshakeTimer);
        handshakeTimer = null;
      }
      retryDelay = 2000;
      bridgeActive = true;
      relayBrokenCount = 0;
      refusedStreak = 0;
      dormantProbeRound = 0;
      failLogCount = 0;
      sessionWorkingMode = lastMode === "relay" ? "relay" : "native";
      try { localStorage.setItem("flowcue_ws_ep", String(endpointIdx % WS_ENDPOINTS.length)); } catch (_) {}
      try { localStorage.setItem("flowcue_ws_mode", sessionWorkingMode); } catch (_) {}
      preferredIdx = endpointIdx % WS_ENDPOINTS.length;
      startBadge();
      lastReportedUrl = cleanCurrentUrl();
      sendToExtension("keepTabAwake", {}).catch(() => {});
      log(`✅ 已连接桌面软件 (${wsUrl}，通道=${sessionWorkingMode === "native" ? "页面直连" : "插件后台中转"})，全局托管功能已启用`);
    }

    async function handleMessage(msg, wsUrl) {
      const action = msg.action || msg.type;
      if (action === "read_local_image_response" && msg.request_id && pendingLocalImageReads.has(msg.request_id)) {
        const resolver = pendingLocalImageReads.get(msg.request_id);
        if (resolver) resolver(msg);
        return;
      }
      if (action === "flow_desktop_download_response" && msg.request_id && pendingFlowDownloads.has(msg.request_id)) {
        const resolver = pendingFlowDownloads.get(msg.request_id);
        if (resolver) resolver(msg);
        return;
      }
      if (action === "flow_video_chunk_response" && msg.request_id && pendingFlowChunks.has(msg.request_id)) {
        const resolver = pendingFlowChunks.get(msg.request_id);
        if (resolver) resolver(msg);
        return;
      }
      if (action === "gpt_task_result_ack" && msg.request_id && pendingFlowImageResultAcks.has(msg.request_id)) {
        const resolver = pendingFlowImageResultAcks.get(msg.request_id);
        pendingFlowImageResultAcks.delete(msg.request_id);
        if (resolver) resolver(msg);
        return;
      }
      if (action === "server_hello" || action === "pong" || msg.server === "FlowCue") {
        confirmHandshake(wsUrl);
        if (action === "server_hello" || action === "pong") return;
      }
      if (["ping", "get_points", "get_current_url", "clear_tasks", "clear_media", "upload_images", "run_tasks", "execute_tasks", "stop_tasks", "close_browser",
           "locate_browser", "set_instance_name", "reset_instance_id", "execute_gpt_tasks", "stop_gpt_tasks"].includes(action)) {
        confirmHandshake(wsUrl);
      }

      if (action === "ping") { send({ type: "pong" }); return; }

      if (action === "get_current_url") {
        const curUrl = cleanCurrentUrl();
        const em = cachedEmail || readEmailCheap();
        const plat = isVidsPage() ? "vids" : "flow";
        send({
          action: "get_current_url_response",
          request_id: msg.request_id,
          success: true,
          client_id: clientId,
          email: em,
          url: curUrl,
          platform: plat,
          data: {
            url: curUrl,
            email: em,
            platform: plat,
            client_id: clientId
          }
        });
        return;
      }

      // ===== 定位浏览器 / 全局巡航：窗口切到最前 + 页面横幅 + 标题闪烁 =====
      if (action === "locate_browser") {
        const params = msg.params || {};
        const isSilent = !!params.silent;
        const secs = Math.max(1, Math.min(30, Number(params.seconds) || (isSilent ? 2 : 10)));
        if (!isSilent) {
          locateFlashUntil = Date.now() + secs * 1000;
          applyTitleBadge();
          showLocateBanner(secs);
          setTimeout(applyTitleBadge, secs * 1000 + 100);
        } else {
          applyTitleBadge();
        }
        const r = await sendToExtension("focusMyTab", { silent: isSilent });
        send({ action: "locate_browser_response", request_id: msg.request_id, success: true, client_id: clientId,
               data: { focused: !!(r && r.ok), error: (r && r.error) || "" } });
        return;
      }

      if (action === "set_instance_name") {
        const name = String((msg.params || {}).name || "");
        const r = await sendToExtension("setInstanceName", { name });
        if (r && r.instance_id) identity.instance_name = r.instance_name || "";
        applyTitleBadge();
        send({ action: "set_instance_name_response", request_id: msg.request_id, success: !!(r && r.instance_id), client_id: clientId });
        send({ type: "online", client_id: clientId, email: readEmailCheap(), url: cleanCurrentUrl(), platform: isVidsPage() ? "vids" : "flow" });
        return;
      }

      // 桌面软件检测到 ID 重复（浏览器配置被复制）时，要求本浏览器重新生成 ID 并重连
      if (action === "reset_instance_id") {
        const r = await sendToExtension("resetInstanceId", {});
        if (r && r.instance_id) {
          log("已重新生成浏览器唯一 ID:", identity.instance_id, "→", r.instance_id);
          identity = { instance_id: r.instance_id, instance_name: r.instance_name || "", browser_session: r.browser_session || "" };
          applyTitleBadge();
        }
        try { socket && socket.close(); } catch (_) {}
        return;
      }

      if (action === "get_points") {
        const p = msg.params || {};
        const pts = await probePoints({
          force: !!p.force,
          expectChangeFrom: (p.expect_change_from != null && p.expect_change_from !== "") ? Number(p.expect_change_from) : null,
          settleWaitMs: Math.max(0, Math.min(5000, Number(p.settle_wait_ms) || 0)),
        });
        const curUrl = cleanCurrentUrl();
        send({
          action: "get_points_response",
          request_id: msg.request_id,
          success: pts !== null,
          client_id: clientId,
          email: cachedEmail || readEmailCheap(),
          url: curUrl,
          data: {
            remaining_points: pts,
            email: cachedEmail || readEmailCheap(),
            url: curUrl,
            client_id: clientId,
            mode: isVidsPage() ? "vids" : "flow",
            unlimited: isVidsPage()
          }
        });
        return;
      }

      if (action === "clear_tasks") {
        let ok = true, err = "";
        try {
          if (typeof batchPromise !== "undefined" && batchPromise) {
            ok = false; err = "插件队列正在运行，请先停止";
          } else {
            const n = (state.tasks || []).length;
            state.tasks = [];
            state.taskRecord = {};
            state.activeTasksQueue = [];
            state.currentIndex = 0;
            state.currentLineIndex = 0;
            state.retryCount = 0;
            try { renderTable(); } catch (e) {}
            await saveState();
            try { showToast("已由桌面软件清空全部任务列表"); } catch (e) {}
            log("已清空任务列表, 原任务数:", n);
            err = String(n);
          }
        } catch (e) { ok = false; err = String(e && e.message || e); }
        send({ action: "clear_tasks_response", request_id: msg.request_id, success: ok,
               error: ok ? "" : err, data: { cleared: ok ? parseInt(err, 10) || 0 : 0 } });
        return;
      }

      if (action === "clear_media") {
        let result = { success: false };
        const p = msg.params || {};
        if (isVidsPage()) {
          // Google Vids 页面：绝不执行清空，直接回复「已跳过」
          log("🛡️ 收到 clear_media 指令，但当前为 Google Vids 页面，已跳过（不清理 Vids 媒体）");
          send({ action: "clear_media_response", request_id: msg.request_id, success: true, error: "",
                 data: { success: true, skipped: true, platform: "vids", before: 0, after: 0,
                         note: "Google Vids 页面，已跳过（不清理 Vids 媒体）" } });
          return;
        }
        try {
          result = await clearFlowMedia({
            waitForRenderMs: Math.max(0, Number(p.wait_for_render_ms) || 0),
            pageReadyTimeoutMs: Math.max(0, Number(p.page_ready_timeout_sec) || 0) * 1000,
          });
        } catch (e) {
          result = { success: false, error: String(e && e.message || e) };
        }
        send({ action: "clear_media_response", request_id: msg.request_id, success: !!result.success,
               error: result.error || "", data: result });
        return;
      }

      // ===== 全局托管模式 =====
      if (action === "upload_images") {
        try { await sendToExtension("keepTabAwake", {}); } catch (_) {}
        const p = msg.params || {};
        const needRestoreAwake = !isVidsPage() && !state.isRunning && !batchPromise;
        if (needRestoreAwake) {
          try { enableTabKeepAlive(); } catch (_) {}
        }
        let data;
        let clearInfo = null;
        let agentInfo = null;
        try {
          if (isVidsPage()) {
            // Google Vids 模式下无需预先批量上传图片，而是在执行任务时逐个上传到「添加动画」输入框
            data = { uploaded: p.paths || [], skipped: [], failed: [], errors: {}, mode: "vids" };
          } else {
            let stage1TimedOut = false;
            if (p.clear_before_upload) {
              try {
                clearInfo = await clearFlowMedia({
                  waitForRenderMs: Math.max(0, Number(p.wait_for_render_ms) || 1800),
                  pageReadyTimeoutMs: Math.max(0, Number(p.page_ready_timeout_sec) || 0) * 1000,
                });
                agentInfo = { wasOn: !!clearInfo.agentWasOn, closed: !!clearInfo.agentClosed };
                if (clearInfo && clearInfo.timedOut) stage1TimedOut = true;
              } catch (ce) {
                clearInfo = { success: false, error: String(ce && ce.message || ce) };
                log("上传前清空页面媒体异常（继续尝试关闭智能体并上传）:", ce);
                try { agentInfo = await ensureFlowAgentModeOff({ maxWaitMs: 4500, probeWaitMs: 800 }); } catch (_) {}
              }
            } else {
              try {
                agentInfo = await ensureFlowAgentModeOff({ maxWaitMs: 4500, probeWaitMs: 800 });
              } catch (_) {}
            }
            if (stage1TimedOut) {
              const errMsg = clearInfo?.error || "Flow 页面加载超时（超过 30 秒）";
              const allPaths = Array.isArray(p.paths) ? p.paths : [];
              const errs = {};
              allPaths.forEach(fp => { errs[fp] = errMsg; });
              data = { uploaded: [], skipped: [], failed: allPaths, errors: errs, timed_out: true };
            } else {
              try {
                data = await uploadPathsToFlow(p.paths || [], { timeoutMs: Math.max(10, Number(p.timeout_seconds) || 60) * 1000 });
              } catch (e) {
                data = { uploaded: [], skipped: [], failed: p.paths || [], errors: { _all: String(e && e.message || e) } };
              }
            }
          }
        } finally {
          if (needRestoreAwake && !state.isRunning && !batchPromise) {
            try { disableTabKeepAlive(); } catch (_) {}
          }
        }
        send({
          action: "upload_images_response",
          request_id: msg.request_id,
          success: !data.failed.length,
          client_id: clientId,
          data: {
            ...data,
            upload_id: p.upload_id || "",
            ...(clearInfo ? { clear_info: clearInfo } : {}),
            ...(agentInfo ? { agent_info: agentInfo } : {}),
          },
        });
        return;
      }

      if (action === "run_tasks") {
        try { await sendToExtension("keepTabAwake", {}); } catch (_) {}
        const p = msg.params || {};
        const batchId = p.batch_id || "";
        const reply = (ok, error, extra = {}) => send({ action: "run_tasks_response", request_id: msg.request_id, success: ok,
                                                       error: error || "", client_id: clientId, data: { batch_id: batchId, ...extra } });
        if (typeof batchPromise !== "undefined" && batchPromise) { reply(false, "插件队列正在运行，请先停止"); return; }
        if (!location.href.includes("/project/") && !isVidsPage()) { reply(false, "浏览器当前不在 Flow 或 Google Vids 项目页面"); return; }
        let count = 0;
        try {
          if (p.clear_existing !== false) {
            state.tasks = []; state.taskRecord = {}; state.activeTasksQueue = [];
            state.currentIndex = 0; state.currentLineIndex = 0; state.retryCount = 0;
          }
          count = importTaskList(Array.isArray(p.tasks) ? p.tasks : []);
          if (p.fail_fast_sec != null && Number.isFinite(Number(p.fail_fast_sec))) {
            const ffs = Math.max(3, Math.min(120, Number(p.fail_fast_sec)));
            state.tasks.forEach(t => { if (t) t.failFastSec = ffs; });
          }
          if (p.max_wait_sec != null && Number.isFinite(Number(p.max_wait_sec))) {
            const mws = Math.max(30, Math.min(600, Number(p.max_wait_sec)));
            state.tasks.forEach(t => { if (t) t.maxWaitSec = mws; });
          }
          try { renderTable(); } catch (_) {}
          await saveState();
        } catch (e) { reply(false, "导入任务失败：" + String(e && e.message || e)); return; }
        if (!count) { reply(false, "没有可导入的任务"); return; }
        reply(true, "", { count });
        try { showToast(`🤖 托管模式：已接收 ${count} 个任务，开始生成`, 4000); } catch (_) {}

        let clearRunTimedOut = false;
        let clearRunErr = "";
        if (p.clear_before_run && !isVidsPage()) {
          try {
            const cr = await clearFlowMedia({
              waitForRenderMs: Math.max(0, Number(p.wait_for_render_ms) || 1800),
              pageReadyTimeoutMs: Math.max(0, Number(p.page_ready_timeout_sec) || 0) * 1000,
            });
            if (cr && cr.timedOut) {
              clearRunTimedOut = true;
              clearRunErr = cr.error || "Flow 页面加载超时（超过 30 秒）";
            }
          } catch (ce) {
            log("无图任务启动前清空页面媒体异常:", ce);
          }
        }

        const preRunPoints = cachedPoints;
        if (clearRunTimedOut) {
          state.tasks.forEach((t, i) => {
            if (!t) return;
            const len = Math.max(1, getTaskPromptEntries(t).length);
            t.status = Array(len).fill("failed");
            t.message = Array(len).fill(clearRunErr);
          });
        } else {
          state._vidsQuotaExhaustedReason = "";
          hostedStatusHook = (r, l, status, message) => {
            if (isVidsPage() && status === "pending" && String(message || "").includes("正在上传图片")) {
              send({ type: "hosted_task_status", batch_id: batchId, client_id: clientId, row: r, line: l, status: "uploading", platform: "vids", message: message || "",
                     task_id: (state.tasks[r] || {}).task_id || "", target_video_path: (state.tasks[r] || {}).target_video_path || "",
                     download_path: (state.tasks[r] || {}).download_path || "", image_name: (state.tasks[r] || {}).image?.displayName || "" });
              return;
            }
            if (status !== "success" && status !== "failed") return;
            const t = state.tasks[r] || {};
            const msgStr = String(message || "");
            const isVidsQuotaEvt = isVidsPage() && status === "failed" && msgStr.includes("[VIDS_QUOTA_EXHAUSTED]");
            send({
              type: "hosted_task_status",
              batch_id: batchId,
              client_id: clientId,
              row: r,
              line: l,
              status,
              platform: isVidsPage() ? "vids" : "flow",
              message: msgStr,
              ...(isVidsQuotaEvt ? { error_code: "VIDS_QUOTA_EXHAUSTED", quota_exhausted: true } : {}),
              task_id: t.task_id || "",
              target_video_path: t.target_video_path || "",
              download_path: t.download_path || "",
              image_name: t.image?.displayName || "",
              end_image_name: t.endImage?.displayName || ""
            });
          };
          try { await startBatch(); } catch (e) { log("托管批次异常", e); }
          hostedStatusHook = null;
        }

        const results = state.tasks.map((t, i) => {
          const st = Array.isArray(t.status) ? t.status : [];
          const ok = st.length > 0 && st.every(s => s === "success");
          const msgs = (Array.isArray(t.message) ? t.message : []).filter(Boolean);
          return { row: i, task_id: t.task_id || "", target_video_path: t.target_video_path || "",
                   download_path: t.download_path || "", image_name: t.image?.displayName || "",
                   end_image_name: t.endImage?.displayName || "",
                   status: ok ? "success" : "failed", message: ok ? "" : (msgs[msgs.length - 1] || "未完成") };
        });
        // 无论全部成功、部分成功部分失败还是全部失败，批次结束后立刻强制刷新一次真实最新积分并随结单回报给桌面端持久化保存
        const postRunPoints = await probePoints({
          force: true,
          expectChangeFrom: preRunPoints,
          settleWaitMs: 1200,
        }).catch(() => cachedPoints);
        log(`🏁 托管批次结束，最新积分已刷新: ${preRunPoints} → ${postRunPoints}`);
        const vidsQuotaReason = isVidsPage() ? String(state._vidsQuotaExhaustedReason || "").trim() : "";
        send({
          type: "hosted_batch_finished",
          batch_id: batchId,
          client_id: clientId,
          platform: isVidsPage() ? "vids" : "flow",
          email: cachedEmail || readEmailCheap(),
          ...(postRunPoints !== null && postRunPoints !== undefined ? { remaining_points: postRunPoints } : {}),
          ...(vidsQuotaReason ? { quota_exhausted: true, error_code: "VIDS_QUOTA_EXHAUSTED", quota_reason: vidsQuotaReason } : {}),
          results,
          stopped: typeof isStopRequested !== "undefined" && !!isStopRequested
        });
        return;
      }

      if (action === "execute_tasks") {
        try { await sendToExtension("keepTabAwake", {}); } catch (_) {}
        if (typeof batchPromise !== "undefined" && batchPromise) return;
        const incomingTasks = Array.isArray(msg.tasks) ? msg.tasks : [];
        if (!incomingTasks.length) return;
        try {
          state.tasks = []; state.taskRecord = {}; state.activeTasksQueue = [];
          state.currentIndex = 0; state.currentLineIndex = 0; state.retryCount = 0;
          importTaskList(incomingTasks);
          try { renderTable(); } catch (_) {}
          await saveState();
          await startBatch();
        } catch (e) {
          log("自动轮询批次执行异常", e);
        }
        const reportData = state.tasks.map((t, i) => {
          const st = Array.isArray(t.status) ? t.status : [];
          const ok = st.length > 0 && st.every(s => s === "success");
          const msgs = (Array.isArray(t.message) ? t.message : []).filter(Boolean);
          return {
            index: t.segment_index != null ? (Number(t.segment_index) - 1) : i,
            prompt: t.text || "",
            image_name: t.image?.displayName || "",
            end_image_name: t.endImage?.displayName || "",
            download_path: t.download_path || "",
            status: ok ? "success" : "failed",
            message: ok ? "" : (msgs[msgs.length - 1] || "未完成")
          };
        });
        const pts = await probePoints().catch(() => null);
        send({ type: "execution_report", batch_id: msg.batch_id || "", client_id: clientId, remaining_points: pts, data: reportData });
        return;
      }

      if (action === "execute_gpt_tasks") {
        if (isVidsPage()) {
          log("⚠️ Google Vids 页面不支持 Flow 生图指令，已忽略 execute_gpt_tasks");
          return;
        }
        runFlowImageBatch(msg.batch_id || "", Array.isArray(msg.tasks) ? msg.tasks : [], msg.settings || {}).catch((err) => {
          log("Flow 生图批次未捕获异常:", err);
        });
        return;
      }

      if (action === "stop_gpt_tasks") {
        flowImageStopRequested = true;
        if (flowImageBatchRunning && !(typeof batchPromise !== "undefined" && batchPromise)) {
          isStopRequested = true;
        }
        send({ action: "stop_gpt_tasks_response", request_id: msg.request_id, success: true, client_id: clientId });
        return;
      }

      if (action === "stop_tasks") {
        try { if (typeof batchPromise !== "undefined" && batchPromise) stopBatch(); } catch (_) {}
        send({ action: "stop_tasks_response", request_id: msg.request_id, success: true, client_id: clientId });
        return;
      }

      if (action === "close_browser") {
        const token = (msg.params && msg.params.token) || "";
        log("收到桌面软件指令：关闭浏览器, token=", token);
        if (token) {
          // 在标题中写入唯一标记，桌面软件据此找到本浏览器窗口并关闭整个浏览器进程
          const marker = `[${token}] `;
          const applyMarker = () => {
            if (!document.title.startsWith(marker)) document.title = marker + document.title.replace(/^\[FLOWCLOSE-[^\]]*\]\s*/, "");
          };
          applyMarker();
          const iv = setInterval(applyMarker, 200);
          setTimeout(() => clearInterval(iv), 15000);
        }
        send({ action: "close_browser_response", request_id: msg.request_id, success: true, client_id: clientId, token });
        
        // 插件优先自己关闭所有窗口（精确且安全）
        setTimeout(() => { sendToExtension("closeBrowser", {}); }, 200);
        return;
      }
    }

    // ===== Google Flow 全自动生图引擎（图片模式 · Nano Banana 3 / 2.1 / 2 Lite · 原图回传 + ACK 握手）=====
    const pendingFlowImageResultAcks = new Map();
    let flowImageBatchRunning = false;
    let flowImageStopRequested = false;

    const FLOW_IMAGE_MODEL_NAMES = {
      nano_banana_3: "Nano Banana 3",
      nano_banana_2_1: "Nano Banana 2.1",
      nano_banana_2_lite: "Nano Banana 2 Lite",
    };

    const _normFlowImgToken = (s) =>
      String(s || "")
        .toLowerCase()
        .replace(/[^\p{L}\p{N}:]+/gu, "")
        .trim();

    function _extractFlowImageMediaId(img) {
      if (!img) return "";
      const direct = String(img.getAttribute?.("data-media-id") || "").trim();
      if (direct) return direct;
      const src = String(img.currentSrc || img.src || "").trim();
      const mAsb = src.match(/\/asb\/([a-zA-Z0-9_-]+)/);
      if (mAsb) return mAsb[1];
      return "";
    }

    function _normalizeFlowImageBaseSrc(src) {
      const s = String(src || "").trim();
      if (!s) return "";
      const noQ = s.split("?")[0];
      return noQ.replace(/=[a-zA-Z0-9_-]+$/, "");
    }

    function _collectFlowGeneratedImageTiles() {
      const imgs = Array.from(
        document.querySelectorAll(
          "flow-image-tile img, flow-tile-container img.fluid-image, flow-tile-container img[data-media-id], img.fluid-image[data-media-id]"
        )
      );
      const out = [];
      const seen = new Set();
      for (const img of imgs) {
        if (!img || !img.isConnected || seen.has(img)) continue;
        seen.add(img);
        if (img.closest("flow-prompt-box, .base-prompt-box, flow-ingredient-bar, #flow-batch-root, .cdk-overlay-container")) {
          continue;
        }
        const src = String(img.currentSrc || img.src || "").trim();
        if (!src || src.startsWith("data:image/svg")) continue;
        const mediaId = _extractFlowImageMediaId(img);
        const baseSrc = _normalizeFlowImageBaseSrc(src);
        out.push({ img, src, mediaId, baseSrc });
      }
      return out;
    }

    function _buildFlowHighResCandidateUrls(rawSrc) {
      const src = String(rawSrc || "").trim();
      if (!src) return [];
      const cands = [];
      const add = (u) => {
        if (u && !cands.includes(u)) cands.push(u);
      };
      // Google Flow /asb/...=s512-rw 或 googleusercontent =w512-h512 等缩略图直链升级为原图尺寸 (=s0 / =s2048)
      if (/\/asb\/|googleusercontent\.com/i.test(src)) {
        const stripped = src.replace(/=[a-zA-Z0-9_-]+(?=(?:\?|$))/, "");
        if (stripped !== src) {
          add(`${stripped}=s0`);
          add(`${stripped}=s2048`);
        } else if (!src.includes("=") && !src.includes("?")) {
          add(`${src}=s0`);
          add(`${src}=s2048`);
        }
      }
      add(src);
      return cands;
    }

    async function _fetchFlowImageAsDataUrl(rawSrc) {
      const cands = _buildFlowHighResCandidateUrls(rawSrc);
      let lastErr = "无可用图片地址";
      for (const u of cands) {
        try {
          const resp = await sendToExtension("fetchImageDataUrl", { url: u });
          if (resp && resp.ok && typeof resp.dataUrl === "string" && resp.dataUrl.startsWith("data:image/")) {
            const mime = String(resp.mime || "").toLowerCase();
            const ext = mime.includes("jpeg") ? "jpg" : (mime.includes("webp") ? "webp" : "png");
            return { ok: true, dataUrl: resp.dataUrl, ext, size: Number(resp.size || 0), url: u };
          }
          if (resp && resp.error) lastErr = resp.error;
        } catch (e) {
          lastErr = String(e?.message || e);
        }
        // 页面同源兜底 fetch（带 Cookie）
        if (/^https:\/\/flow\.google\.com\//i.test(u)) {
          try {
            const r = await fetch(u, { credentials: "include" });
            if (r.ok) {
              const blob = await r.blob();
              if (blob && blob.size >= 1024 && String(blob.type || "").startsWith("image/")) {
                const dataUrl = await new Promise((resolve, reject) => {
                  const fr = new FileReader();
                  fr.onload = () => resolve(String(fr.result || ""));
                  fr.onerror = () => reject(new Error("FileReader 失败"));
                  fr.readAsDataURL(blob);
                });
                if (dataUrl.startsWith("data:image/")) {
                  const ext = blob.type.includes("jpeg") ? "jpg" : (blob.type.includes("webp") ? "webp" : "png");
                  return { ok: true, dataUrl, ext, size: blob.size, url: u };
                }
              }
            }
          } catch (fe) {
            lastErr = String(fe?.message || fe);
          }
        }
      }
      return { ok: false, error: lastErr };
    }

    function _detectFlowImagePageFeedback() {
      const texts = [];
      const sels = [
        "simple-snack-bar",
        "mat-snack-bar-container",
        ".mdc-snackbar__label",
        "[role='alert']",
        ".error-message",
        "flow-error-banner",
      ];
      for (const sel of sels) {
        for (const el of Array.from(document.querySelectorAll(sel))) {
          if (!el || !el.isConnected || el.closest("#flow-batch-root")) continue;
          const t = String(el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
          if (t) texts.push(t);
        }
      }
      const combined = texts.join(" | ");
      if (!combined) return null;
      if (/配额|额度|上限|点数不足|积分不足|點數不足|積分不足|余额不足|quota|rate\s*limit|too\s+many\s+requests|daily\s+limit|out\s+of\s+credits|not\s+enough\s+credits|reached\s+(?:your|the)\s+[^.|]{0,25}limit/i.test(combined)) {
        return { kind: "quota", text: combined.slice(0, 180) };
      }
      if (/违反|政策|安全|不适宜|受限|无法生成|無法產生|violat|safety|policy|blocked|unable\s+to\s+generate|prohibited/i.test(combined)) {
        return { kind: "refusal", text: combined.slice(0, 180) };
      }
      return null;
    }

    async function _syncFlowImageSettings(opts = {}) {
      const targetModelId = String(opts.modelId || "nano_banana_3").trim() || "nano_banana_3";
      const targetModelName = FLOW_IMAGE_MODEL_NAMES[targetModelId] || targetModelId;
      const targetAspect = String(opts.aspectRatio || "").trim();
      const targetRes = String(opts.resolution || "2K").trim().toUpperCase();
      const targetThinking = String(opts.thinkingLevel || "中").trim();

      try { await ensureFlowAgentModeOff({ maxWaitMs: 4500, probeWaitMs: 600 }); } catch (_) {}

      let settingsBtn = null;
      for (let i = 0; i < 10; i++) {
        settingsBtn = findFlowSettingsTriggerButton();
        if (settingsBtn) break;
        await delay(400);
      }
      if (!settingsBtn) {
        throw new Error("未找到 Flow 设置按钮，无法切换至图片模式");
      }

      const queryOverlay = () => {
        const list = Array.from(
          document.querySelectorAll(".cdk-overlay-pane flow-prompt-box-settings, flow-prompt-box-settings, .settings-content-overlay")
        );
        return list.find((el) => el && el.isConnected !== false) || null;
      };

      const ensureOverlayOpen = async () => {
        let ov = queryOverlay();
        if (ov) return ov;
        for (let r = 0; r < 3; r++) {
          const btn = findFlowSettingsTriggerButton() || settingsBtn;
          await clickElementWithCdpFallback(btn, r > 0);
          for (let w = 0; w < 8; w++) {
            await delay(250);
            ov = queryOverlay();
            if (ov) return ov;
          }
        }
        return null;
      };

      const closeOverlay = async () => {
        if (!queryOverlay()) return;
        try {
          document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, composed: true }));
        } catch (_) {}
        await delay(200);
        if (queryOverlay()) {
          const btn = findFlowSettingsTriggerButton();
          if (btn) {
            try { btn.click(); } catch (_) {}
            await delay(200);
          }
        }
      };

      let overlay = await ensureOverlayOpen();
      if (!overlay) {
        throw new Error("未能展开 Flow 设置面板");
      }

      try {
        // 1) 切换「模式」→「图片」
        const modeGroups = Array.from(
          overlay.querySelectorAll("flow-toggles[aria-label], mat-button-toggle-group, [role='radiogroup']")
        );
        const modeGroup = modeGroups.find((g) => /模式|mode/i.test(g.getAttribute("aria-label") || "")) ||
          modeGroups.find((g) => /图片|圖片|image/i.test(g.textContent || "") && /视频|影片|video/i.test(g.textContent || ""));
        if (modeGroup) {
          const radios = Array.from(modeGroup.querySelectorAll("button[role='radio'], mat-button-toggle button"));
          const imgRadio = radios.find((b) => {
            const ic = Array.from(b.querySelectorAll("mat-icon")).some((m) => (m.textContent || "").trim() === "image");
            const txt = (b.textContent || "").trim();
            return ic || /(^|\s)(图片|圖片|image)(\s|$)/i.test(txt);
          });
          if (imgRadio && imgRadio.getAttribute("aria-checked") !== "true") {
            log("[FlowImage] 正在切换 Flow 模式 → 图片");
            await clickElementWithCdpFallback(imgRadio, false);
            await delay(450);
            overlay = (await ensureOverlayOpen()) || overlay;
          }
        }

        // 2) 选择图片模型（Nano Banana 3 / Nano Banana 2.1 / Nano Banana 2 Lite）
        const findImgModelTrigger = (root) => {
          if (!root) return null;
          const byContent = root.querySelector(".model-select-trigger-content")?.closest("button");
          if (byContent) return byContent;
          return root.querySelector("button[aria-label='选择模型系列'], button[aria-label='選取模型系列'], button[aria-label*='模型'], button[aria-label*='model' i]");
        };
        let modelBtn = findImgModelTrigger(overlay);
        if (modelBtn) {
          const curTxt = (modelBtn.textContent || "").replace(/arrow_drop_down/gi, "").trim();
          const wantNorm = _normFlowImgToken(targetModelName);
          if (!_normFlowImgToken(curTxt).includes(wantNorm)) {
            log(`[FlowImage] 切换图片模型: "${curTxt}" → "${targetModelName}"`);
            for (const useCdp of [false, true]) {
              const curOv = (await ensureOverlayOpen()) || overlay;
              modelBtn = findImgModelTrigger(curOv);
              if (!modelBtn) break;
              await clickElementWithCdpFallback(modelBtn, useCdp);
              let items = [];
              for (let w = 0; w < 8; w++) {
                await delay(180);
                items = Array.from(document.querySelectorAll(".cdk-overlay-pane [role='menuitem'], .mat-mdc-menu-panel [role='menuitem']"))
                  .filter((el) => el && el.isConnected && fcIsVisible(el));
                if (items.length) break;
              }
              const hit = items.find((it) => _normFlowImgToken(it.textContent || "").includes(wantNorm));
              if (hit) {
                await clickElementWithCdpFallback(hit, useCdp);
                await delay(450);
                overlay = (await ensureOverlayOpen()) || queryOverlay();
                const afterBtn = findImgModelTrigger(overlay);
                const afterTxt = afterBtn ? (afterBtn.textContent || "").replace(/arrow_drop_down/gi, "").trim() : "";
                if (!afterBtn || _normFlowImgToken(afterTxt).includes(wantNorm)) break;
              } else {
                try {
                  document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true }));
                } catch (_) {}
                await delay(200);
              }
            }
          }
        }

        overlay = (await ensureOverlayOpen()) || overlay;
        if (!overlay) return;

        // 3) 设置宽高比（按任务尺寸 9:16 / 16:9 / 1:1 / 3:4 / 4:3 / 2:3 / 3:2）
        if (targetAspect && /^\d+:\d+$/.test(targetAspect)) {
          const ratioBtn =
            overlay.querySelector("button.aspect-ratio-menu-trigger") ||
            Array.from(overlay.querySelectorAll("button")).find((b) => /宽高比|寬高比|aspect\s*ratio/i.test(b.getAttribute("aria-label") || ""));
          if (ratioBtn) {
            const curRatioTxt = (ratioBtn.textContent || "").trim();
            if (!curRatioTxt.includes(targetAspect)) {
              log(`[FlowImage] 切换画幅比例: "${curRatioTxt}" → "${targetAspect}"`);
              await clickElementWithCdpFallback(ratioBtn, false);
              let rItems = [];
              for (let w = 0; w < 8; w++) {
                await delay(160);
                rItems = Array.from(
                  document.querySelectorAll(".cdk-overlay-pane [role='menuitemradio'], .cdk-overlay-pane [role='menuitem']")
                ).filter((el) => el && el.isConnected && fcIsVisible(el));
                if (rItems.length) break;
              }
              const rHit = rItems.find((it) => {
                const t = (it.textContent || "").replace(/\s+/g, " ").trim();
                return new RegExp(`(?:^|\\s)${targetAspect.replace(":", "\\:")}(?:\\s|$)`).test(t);
              });
              if (rHit) {
                await clickElementWithCdpFallback(rHit, false);
                await delay(300);
              } else {
                try {
                  document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true }));
                } catch (_) {}
              }
            }
          }
        }

        overlay = (await ensureOverlayOpen()) || overlay;
        if (!overlay) return;

        // 4) 强制设置输出数量为 x1（严格 1 对 1 防止多出图混淆占位）
        const groupsNow = Array.from(overlay.querySelectorAll("flow-toggles, mat-button-toggle-group, [role='radiogroup']"));
        const countGroup =
          groupsNow.find((g) => /输出数量|輸出數量|outputs/i.test(g.getAttribute("aria-label") || "")) ||
          groupsNow.find((g) => /\bx1\b/i.test(g.textContent || "") && /\bx2\b/i.test(g.textContent || ""));
        if (countGroup) {
          const x1Btn = Array.from(countGroup.querySelectorAll("button[role='radio'], mat-button-toggle button"))
            .find((b) => /^x\s*1$/i.test((b.textContent || "").trim()));
          if (x1Btn && x1Btn.getAttribute("aria-checked") !== "true") {
            await clickElementWithCdpFallback(x1Btn, false);
            await delay(200);
          }
        }

        // 5) 图片分辨率（1K / 2K，仅 Nano Banana 3 等支持该选项的模型显示）
        if (targetRes === "1K" || targetRes === "2K") {
          const resGroup =
            groupsNow.find((g) => /图片分辨率|圖片解析度|resolution/i.test(g.getAttribute("aria-label") || "")) ||
            groupsNow.find((g) => /\b1K\b/i.test(g.textContent || "") && /\b2K\b/i.test(g.textContent || ""));
          if (resGroup) {
            const resBtn = Array.from(resGroup.querySelectorAll("button[role='radio'], mat-button-toggle button"))
              .find((b) => (b.textContent || "").trim().toUpperCase() === targetRes);
            if (resBtn && resBtn.getAttribute("aria-checked") !== "true") {
              await clickElementWithCdpFallback(resBtn, false);
              await delay(200);
            }
          }
        }

        // 6) 思考等级（低 / 中 / 高，支持该选项的模型显示）
        const thinkMap = {
          "低": /^(低|low)$/i,
          "中": /^(中|medium|med)$/i,
          "高": /^(高|high)$/i,
        };
        const thinkRe = thinkMap[targetThinking];
        if (thinkRe) {
          const thinkGroup =
            groupsNow.find((g) => /思考等级|思考等級|thinking/i.test(g.getAttribute("aria-label") || "")) ||
            groupsNow.find((g) => /低/.test(g.textContent || "") && /中/.test(g.textContent || "") && /高/.test(g.textContent || ""));
          if (thinkGroup) {
            const tBtn = Array.from(thinkGroup.querySelectorAll("button[role='radio'], mat-button-toggle button"))
              .find((b) => thinkRe.test((b.textContent || "").trim()));
            if (tBtn && tBtn.getAttribute("aria-checked") !== "true") {
              await clickElementWithCdpFallback(tBtn, false);
              await delay(200);
            }
          }
        }
      } finally {
        await closeOverlay();
      }
    }

    async function _deliverFlowImageResultWithAck(packet, ackTimeoutMs = 30000) {
      const maxAttempts = 3;
      let lastErr = "桌面端未返回保存确认";
      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        const reqId = `flowimg_ack_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
        const ackPromise = new Promise((resolve) => {
          const timer = setTimeout(() => {
            pendingFlowImageResultAcks.delete(reqId);
            resolve({ _timeout: true });
          }, ackTimeoutMs);
          pendingFlowImageResultAcks.set(reqId, (resp) => {
            clearTimeout(timer);
            resolve(resp);
          });
        });
        send({ ...packet, request_id: reqId, ack_attempt: attempt });
        const ack = await ackPromise;
        if (ack && !ack._timeout) {
          const p = (ack.params && typeof ack.params === "object") ? ack.params : ack;
          if (p.ok) {
            return { ok: true, savedCount: Number(p.saved_count || (packet.images || []).length) };
          }
          lastErr = String(p.error || "桌面端保存图片失败");
          if (p.retryable === false) {
            return { ok: false, reason: String(p.reason || "desktop_save_rejected"), error: lastErr };
          }
        } else {
          lastErr = `等待桌面端保存确认超时 (${Math.round(ackTimeoutMs / 1000)}s)`;
        }
        await delay(1200);
      }
      return { ok: false, reason: "result_delivery_failed", error: lastErr };
    }

    async function runFlowImageBatch(batchId, tasks, settings = {}) {
      if (flowImageBatchRunning) {
        log("⚠️ 当前已有 Flow 生图批次正在运行，忽略重复派单");
        return;
      }
      if (typeof batchPromise !== "undefined" && batchPromise) {
        send({
          type: "gpt_batch_finished",
          platform: "flow",
          batch_id: String(batchId || ""),
          client_id: clientId,
          done_count: 0,
          fail_count: (tasks || []).length,
          halted_by_anomaly: true,
          anomaly: { reason: "flow_busy", message: "当前 Flow 浏览器正在执行视频队列，无法同时生图" },
        });
        return;
      }

      flowImageBatchRunning = true;
      flowImageStopRequested = false;
      const prevStop = isStopRequested;
      isStopRequested = false;
      const bid = String(batchId || "");
      const taskList = Array.isArray(tasks) ? tasks : [];
      const timeoutMs = Math.max(60000, Math.min(900000, Number(settings.timeout_ms) || 300000));
      const uploadTimeoutMs = Math.max(30000, Math.min(600000, Number(settings.upload_timeout_ms) || 120000));
      const maxConsec = Math.max(1, Math.min(20, Number(settings.max_consecutive_fails) || 3));
      const flowModel = String(settings.flow_image_model || "nano_banana_3").trim() || "nano_banana_3";
      const flowRes = String(settings.flow_image_resolution || "2K").trim() || "2K";
      const flowThinking = String(settings.flow_image_thinking || "中").trim() || "中";

      const sessionHarvestedMediaIds = new Set();
      let doneCount = 0;
      let failCount = 0;
      let skippedCount = 0;
      let consecutiveFails = Math.max(0, Number(settings.initial_consecutive_fails) || 0);
      let haltedByAnomaly = false;
      let anomalyInfo = null;

      try { await sendToExtension("keepTabAwake", {}); } catch (_) {}
      try { enableTabKeepAlive(); } catch (_) {}

      const reportFail = (taskId, reason, errMsg, hardStop = false, skipOnly = false, extraMeta = {}) => {
        failCount += 1;
        if (skipOnly) skippedCount += 1;
        else consecutiveFails += 1;
        const willHalt = !skipOnly && (hardStop || consecutiveFails >= maxConsec);
        send({
          type: "gpt_task_status",
          platform: "flow",
          batch_id: bid,
          client_id: clientId,
          task_id: taskId,
          status: "failed",
          reason,
          error: errMsg,
          hard_stop: willHalt,
          skip_only: skipOnly,
          consecutive_fails: consecutiveFails,
          max_consecutive_fails: maxConsec,
          ...extraMeta,
        });
        if (willHalt) {
          haltedByAnomaly = true;
          const finalReason = hardStop ? reason : "consecutive_failures";
          anomalyInfo = {
            reason: finalReason,
            message: hardStop ? errMsg : `Flow 生图连续失败 ${consecutiveFails}/${maxConsec} 次：${errMsg}`,
            task_id: taskId,
            hard_stop: true,
            consecutive_fails: consecutiveFails,
            max_consecutive_fails: maxConsec,
            ...extraMeta,
          };
          send({
            type: "gpt_account_anomaly",
            platform: "flow",
            batch_id: bid,
            client_id: clientId,
            instance_id: identity?.instance_id || "",
            email: cachedEmail || readEmailCheap(),
            ...anomalyInfo,
          });
          return true;
        }
        return false;
      };

      try {
        try { showToast(`🌊 全自动生图(Flow)：接收 ${taskList.length} 条任务，准备切换图片模式`, 3500); } catch (_) {}
        for (const task of taskList) {
          if (flowImageStopRequested) break;
          const tid = String(task.task_id || task.id || "");
          const tName = String(task.name || tid);
          const finalPrompt = String(task.final_prompt || task.prompt || "").trim();
          const uploadPaths = Array.isArray(task.upload_paths) ? task.upload_paths.filter(Boolean) : [];
          const sizeRatio = String(task.size || "").trim();

          send({
            type: "gpt_task_status",
            platform: "flow",
            batch_id: bid,
            client_id: clientId,
            task_id: tid,
            status: "running",
            message: `Flow 图片模式准备中 (${FLOW_IMAGE_MODEL_NAMES[flowModel] || flowModel})...`,
          });

          try {
            if (!findFlowSettingsTriggerButton() && !document.querySelector("flow-rich-text-editor div.ProseMirror")) {
              throw Object.assign(new Error("当前页面未检测到 Flow 创作输入框，请确认已打开 Flow 项目页面"), {
                anomaly: "not_on_project_page",
                hardStop: true,
              });
            }

            // 1) 清空上条残留提示词与参考图芯片
            await clearFlowPromptBox(`Flow 生图任务 ${tName}`);
            await delay(250);

            // 2) 同步图片模式 + 模型 + 比例 + x1 + 分辨率/思考等级
            await _syncFlowImageSettings({
              modelId: flowModel,
              aspectRatio: sizeRatio,
              resolution: flowRes,
              thinkingLevel: flowThinking,
            });
            if (flowImageStopRequested) break;

            // 3) 如有参考图：先上传至 Flow 项目素材库，再逐张挂载到当前提示词框
            if (uploadPaths.length > 0) {
              send({
                type: "gpt_task_status",
                platform: "flow",
                batch_id: bid,
                client_id: clientId,
                task_id: tid,
                status: "running",
                message: `Flow 上传参考图 (${uploadPaths.length} 张)...`,
              });
              const upRes = await uploadPathsToFlow(uploadPaths, { timeoutMs: uploadTimeoutMs });
              if (flowImageStopRequested) break;
              if (upRes && upRes.failed && upRes.failed.length > 0) {
                const firstErr = Object.values(upRes.errors || {})[0] || "参考图上传失败";
                throw new Error(`Flow 参考图上传失败：${firstErr}`);
              }
              const pageImgs = getLoadedPageImages();
              for (const fp of uploadPaths) {
                if (flowImageStopRequested) break;
                const fn = getFilenameFromPath(fp);
                const matched = pageImgs.find((im) => isExactAssetNameMatch(fn, im.displayName) || isStrictImageMatch(fn, im.displayName));
                if (!matched) {
                  throw new Error(`Flow 页面素材库未找到刚上传的参考图「${fn}」`);
                }
                await attachImageToPage(matched, "VIDEO_REFERENCES", "start");
                await delay(300);
              }
            }
            if (flowImageStopRequested) break;

            // 4) 拍摄提交前图块快照（严格在参考图上传完毕之后、点击生成之前！）
            const beforeTiles = _collectFlowGeneratedImageTiles();
            const beforeMediaIds = new Set(beforeTiles.map((x) => x.mediaId).filter(Boolean));
            const beforeBaseSrcs = new Set(beforeTiles.map((x) => x.baseSrc).filter(Boolean));

            // 5) 填入提示词（不破坏已挂载的参考图芯片）
            const editor =
              document.querySelector("flow-rich-text-editor.prompt-input div.ProseMirror[contenteditable='true']") ||
              document.querySelector("flow-rich-text-editor div.ProseMirror") ||
              document.querySelector("div.ProseMirror[contenteditable='true']");
            if (!editor) {
              throw new Error("未找到 Flow 提示词输入框 (ProseMirror)");
            }
            placeCaretAtEditorEnd(editor);
            let inserted = false;
            try {
              const view = editor.pmViewDesc && editor.pmViewDesc.view;
              if (view) {
                view.dispatch(view.state.tr.insertText(finalPrompt.replace(/\r?\n+/g, " ")));
                inserted = true;
              }
            } catch (_) {}
            if (!inserted) {
              try { inserted = document.execCommand("insertText", false, finalPrompt.replace(/\r?\n+/g, " ")); } catch (_) {}
            }
            editor.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: finalPrompt }));
            editor.dispatchEvent(new Event("change", { bubbles: true }));
            await delay(250);
            ensurePromptTextPresent(editor, finalPrompt);

            // 6) 等待并点击生成按钮
            const isBtnEnabled = (b) =>
              b && !b.disabled && !b.hasAttribute("disabled") && b.getAttribute("aria-disabled") !== "true" &&
              !b.classList.contains("mat-mdc-button-disabled") && !b.classList.contains("flow-icon-button-disabled");
            let genBtn = null;
            for (let w = 0; w < 20; w++) {
              if (flowImageStopRequested) break;
              genBtn = findFlowGenerateButton();
              if (isBtnEnabled(genBtn)) break;
              await delay(250);
            }
            if (flowImageStopRequested) break;
            if (!genBtn || !isBtnEnabled(genBtn)) {
              const fb = _detectFlowImagePageFeedback();
              if (fb && fb.kind === "quota") {
                throw Object.assign(new Error(`Flow 反馈额度/频率受限：${fb.text}`), {
                  anomaly: "quota_exceeded",
                  hardStop: true,
                  cooldownHours: 24.0,
                  cooldownUntilTs: Math.round(Date.now() / 1000) + 24 * 3600,
                });
              }
              throw new Error("Flow 生成按钮未就绪（可能提示词为空或页面受限）");
            }

            send({
              type: "gpt_task_status",
              platform: "flow",
              batch_id: bid,
              client_id: clientId,
              task_id: tid,
              status: "running",
              message: "Flow 已提交生图，等待成图渲染...",
            });
            await clickElementWithCdpFallback(genBtn, false);
            await delay(1200);

            // 7) 轮询等待新成图渲染完成并监控错误/限额提示
            const deadline = Date.now() + timeoutMs;
            let hitTile = null;
            while (Date.now() < deadline) {
              if (flowImageStopRequested) break;
              const fb = _detectFlowImagePageFeedback();
              if (fb) {
                if (fb.kind === "quota") {
                  throw Object.assign(new Error(`Flow 反馈额度/频率受限：${fb.text}`), {
                    anomaly: "quota_exceeded",
                    hardStop: true,
                    cooldownHours: 24.0,
                    cooldownUntilTs: Math.round(Date.now() / 1000) + 24 * 3600,
                  });
                }
                if (fb.kind === "refusal") {
                  throw Object.assign(new Error(`Flow 安全拦截：${fb.text}`), {
                    anomaly: "content_refusal",
                    skipOnly: true,
                  });
                }
              }

              const curTiles = _collectFlowGeneratedImageTiles();
              for (const item of curTiles) {
                if (item.mediaId && (beforeMediaIds.has(item.mediaId) || sessionHarvestedMediaIds.has(item.mediaId))) {
                  continue;
                }
                if (item.baseSrc && beforeBaseSrcs.has(item.baseSrc)) {
                  continue;
                }
                if (item.img.complete && item.img.naturalWidth >= 128 && item.img.naturalHeight >= 128) {
                  hitTile = item;
                  break;
                }
              }
              if (hitTile) break;
              await delay(1000);
            }

            if (flowImageStopRequested) break;
            if (!hitTile) {
              throw new Error(`Flow 生图超时（已等待 ${Math.round(timeoutMs / 1000)} 秒未检测到新成图）`);
            }

            await delay(600);
            if (hitTile.mediaId) sessionHarvestedMediaIds.add(hitTile.mediaId);

            // 8) 抓取高清原图字节并回传桌面端（带 ACK 确认）
            send({
              type: "gpt_task_status",
              platform: "flow",
              batch_id: bid,
              client_id: clientId,
              task_id: tid,
              status: "running",
              message: "Flow 成图已就绪，正在拉取高清原图回传保存...",
            });
            const fetched = await _fetchFlowImageAsDataUrl(hitTile.src);
            if (!fetched.ok || !fetched.dataUrl) {
              throw new Error(`拉取 Flow 原图失败：${fetched.error || "未知错误"}`);
            }
            const ackRes = await _deliverFlowImageResultWithAck({
              type: "gpt_task_result",
              platform: "flow",
              batch_id: bid,
              client_id: clientId,
              task_id: tid,
              project_name: String(task.project_name || ""),
              stage: String(task.stage || ""),
              slot_label: String(task.slot_label || ""),
              chat_url: cleanCurrentUrl(),
              images: [{ data_url: fetched.dataUrl, ext: fetched.ext || "png" }],
            });
            if (!ackRes.ok) {
              throw Object.assign(new Error(ackRes.error || "桌面端拒收 Flow 成图"), {
                anomaly: ackRes.reason || "result_delivery_failed",
                hardStop: ackRes.reason === "cross_task_duplicate_image",
              });
            }
            doneCount += 1;
            consecutiveFails = 0;
            log(`✅ [FlowImage] 任务「${tName}」完成并已保存 (${Math.round((fetched.size || 0) / 1024)} KB)`);
            await delay(800);
          } catch (taskErr) {
            if (flowImageStopRequested) break;
            const rCode = String(taskErr?.anomaly || "flow_image_failed");
            const rMsg = String(taskErr?.message || taskErr || "Flow 生图失败");
            const extraMeta = {};
            if (taskErr?.resetTime) extraMeta.reset_time = String(taskErr.resetTime);
            if (taskErr?.cooldownHours != null) extraMeta.cooldown_hours = Number(taskErr.cooldownHours);
            if (taskErr?.cooldownUntilTs != null) extraMeta.cooldown_until = Number(taskErr.cooldownUntilTs);
            const halted = reportFail(tid, rCode, rMsg, !!taskErr?.hardStop, !!taskErr?.skipOnly, extraMeta);
            if (halted) break;
          }
        }
      } finally {
        flowImageBatchRunning = false;
        isStopRequested = prevStop;
        try {
          if (!(typeof state !== "undefined" && state?.isRunning) && !(typeof batchPromise !== "undefined" && batchPromise)) {
            disableTabKeepAlive();
          }
        } catch (_) {}
        send({
          type: "gpt_batch_finished",
          platform: "flow",
          batch_id: bid,
          client_id: clientId,
          email: cachedEmail || readEmailCheap(),
          done_count: doneCount,
          fail_count: failCount,
          skipped_count: skippedCount,
          halted_by_anomaly: haltedByAnomaly,
          anomaly: anomalyInfo,
          stopped: !!flowImageStopRequested,
        });
      }
    }

    // ===== 双通道 WebSocket 连接（兼容 v1.2.6 页面直连 + VPN/LNA 插件后台中转）=====
    // 策略：
    //   1. 默认优先使用「页面直连 (native = new WebSocket(wsUrl))」，与 v1.2.6 完全一致，
    //      确保普通网络与多开指纹浏览器（比特、AdsPower、MoreLogin 等）零延迟秒连、不依赖后台唤醒；
    //   2. 若当前端点页面直连失败（如开启 VPN 触发 Chrome 本地网络访问拦截 ERR_BLOCKED_BY_LOCAL_NETWORK_ACCESS_CHECKS），
    //      不等休眠周期，立即在 80ms 内对同一端点尝试「插件后台中转 (relay)」；
    //   3. 仅当本次会话中「插件后台中转」真正完成 FlowCue 双向握手后，才在当前会话内优先尝试中转（失败仍立即回退直连），
    //      绝不因收到 ack 或历史 localStorage 缓存而锁死在单一通道上；
    //   4. onopen 建立后 0ms 立即发送 online + ping 完成握手，浏览器唯一 ID 异步读取后补报，绝不阻塞握手超时。
    let relayBrokenCount = 0;   // 中转通道自身故障次数
    let refusedStreak = 0;      // 连续被拒绝 / 失败次数（未握手成功）
    let attemptNo = 0;          // 连接尝试序号
    let relaySupport = null;    // 插件后台是否支持中转：null 未知 / true / false（旧版后台）
    let failLogCount = 0;
    let lastMode = "native";    // 最近一次尝试使用的通道
    const diagState = { lastReason: "", lastEndpoint: "", lastMode: "", attempts: 0, bg: null };
    try { window.flowcueBridgeDiag = () => ({ ...diagState, relayBrokenCount, refusedStreak, relaySupport, sessionWorkingMode }); } catch (_) {}
    const RELAY_SENDER_MAIN = "flow-main-ws";
    const RELAY_SENDER_ISO = "flow-isolated-ws";
    const relaySockets = new Map();
    window.addEventListener("message", (event) => {
      if (event.source !== window || !event.data || event.data.sender !== RELAY_SENDER_ISO) return;
      const rs = relaySockets.get(event.data.id);
      if (rs) rs._handle(event.data);
    });

    class RelaySocket {
      constructor(url) {
        this.url = url;
        this.isRelay = true;
        this.readyState = 0; // CONNECTING
        this.onopen = null; this.onmessage = null; this.onclose = null; this.onerror = null;
        this._id = "ws_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 9);
        this._acked = false;
        this._closedFired = false;
        relaySockets.set(this._id, this);
        this._post({ op: "open", url });
        // 1.2 秒内中转脚本无回应 → 视为中转通道不可用
        this._ackTimer = setTimeout(() => {
          if (!this._acked) this._fireClose(1006, "relay-no-ack", false);
        }, 1200);
        // 5 秒内既未连上也未关闭 → 视为失败
        this._openTimer = setTimeout(() => {
          if (this.readyState === 0) { this._post({ op: "close" }); this._fireClose(1006, "relay-timeout", false); }
        }, 5000);
      }
      _post(msg) {
        const targetOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
        try { window.postMessage({ sender: RELAY_SENDER_MAIN, id: this._id, ...msg }, targetOrigin); } catch (_) {}
      }
      _handle(m) {
        if (m.event === "ack") {
          this._acked = true; clearTimeout(this._ackTimer);
          return;
        }
        this._acked = true; clearTimeout(this._ackTimer);
        if (m.event === "open") {
          if (this.readyState !== 0) return;
          clearTimeout(this._openTimer);
          this.readyState = 1;
          this._everOpened = true;
          try { this.onopen && this.onopen({ type: "open" }); } catch (e) { console.error(e); }
        } else if (m.event === "message") {
          if (this.readyState !== 1) return;
          try { this.onmessage && this.onmessage({ type: "message", data: m.data }); } catch (e) { console.error(e); }
        } else if (m.event === "error") {
          try { this.onerror && this.onerror({ type: "error" }); } catch (_) {}
        } else if (m.event === "close") {
          this._fireClose(m.code || 1006, m.reason || "", !!(m.opened || this._everOpened));
        }
      }
      _fireClose(code, reason, opened) {
        if (this._closedFired) return;
        this._closedFired = true;
        clearTimeout(this._ackTimer); clearTimeout(this._openTimer);
        this.readyState = 3;
        relaySockets.delete(this._id);
        try { this.onclose && this.onclose({ type: "close", code, reason, opened: !!opened, wasClean: code === 1000 }); } catch (e) { console.error(e); }
      }
      send(data) {
        if (this.readyState !== 1) return;
        this._post({ op: "send", data: String(data) });
      }
      close() {
        if (this.readyState >= 2) return;
        this.readyState = 2;
        this._post({ op: "close" });
        // 等待后台回报 close；兜底 300ms 后本地触发，确保通道切换迅速
        setTimeout(() => this._fireClose(1000, "client-close", !!this._everOpened), 300);
      }
    }

    function isTopWindow() { try { return window.top === window; } catch (_) { return false; } }

    function createBridgeSocket(wsUrl, mode) {
      if (mode === "relay") return new RelaySocket(wsUrl);
      const ws = new WebSocket(wsUrl);
      ws.isRelay = false;
      return ws;
    }

    function noteConnectFailure(mode, url, reason, opened, isFinalForEndpoint) {
      diagState.lastReason = reason; diagState.lastEndpoint = url; diagState.lastMode = mode; diagState.attempts = attemptNo;
      if (!isFinalForEndpoint) return;
      failLogCount++;
      if (failLogCount <= 3 || failLogCount % 12 === 0) {
        const r = String(reason || "").trim();
        const broken = /^relay-|Receiving end|context invalidated|extension-context|url-not-allowed/i.test(r);
        const hint = broken
          ? "（页面直连与插件后台中转均未连上；若开启了 VPN，请在 chrome://extensions 点击 FlowCue 插件的「刷新」后再刷新本页面）"
          : opened
            ? "（已连到本机端口，但不是 FlowCue 软件：可能被其它程序 / 代理占用，正在自动切换备用地址）"
            : "（软件未点击「开始识别」或未运行时属正常；若已开启识别仍连不上，请检查防火墙或刷新插件后重试）";
        log(`连接桌面软件未就绪 #${failLogCount}：端点=${url}，末次通道=${mode === "relay" ? "插件后台中转" : "页面直连"}，原因=${r || "连接被拒绝"} ${hint}`);
      }
    }

    function connect(forcedMode, isFallback, inheritedHijack) {
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      // 严防单标签页并发打开第二条 WebSocket（导致旧连接泄漏占位、新连接被服务端误判为「同一浏览器的第 2 个 Flow 标签页」）
      if (socket && (socket.readyState === 0 || socket.readyState === 1)) {
        if (!forcedMode) return;
        const staleSock = socket;
        socket = null;
        try { staleSock.close(); } catch (_) {}
      }
      if (connectTimer) {
        clearTimeout(connectTimer);
        connectTimer = null;
      }
      if (handshakeTimer) {
        clearTimeout(handshakeTimer);
        handshakeTimer = null;
      }
      handshakeVerified = false;
      attemptNo++;
      lastAttemptAt = Date.now();
      const wsUrl = WS_ENDPOINTS[endpointIdx % WS_ENDPOINTS.length];
      const canRelay = isTopWindow() && relaySupport !== false;
      const primaryMode = !canRelay ? "native" : (sessionWorkingMode === "relay" ? "relay" : "native");
      const mode = (forcedMode === "relay" || forcedMode === "native") ? forcedMode : primaryMode;
      const fallbackMode = (!isFallback && canRelay) ? (mode === "native" ? "relay" : "native") : "";
      const shouldTryRelayOnDormant =
        sessionWorkingMode === "relay" ||
        dormantProbeRound === 0 ||
        (dormantProbeRound % 4 === 0);
      lastMode = mode;

      let currentSocket = null;
      let opened = false;
      try {
        currentSocket = createBridgeSocket(wsUrl, mode);
        socket = currentSocket;
      } catch (e) {
        const errMsg = "创建连接异常：" + String((e && e.message) || e);
        if (fallbackMode && (mode === "relay" || shouldTryRelayOnDormant)) {
          noteConnectFailure(mode, wsUrl, errMsg, false, false);
          reconnectTimer = setTimeout(() => connect(fallbackMode, true, !!inheritedHijack), 50);
          return;
        }
        noteConnectFailure(mode, wsUrl, errMsg, false, true);
        refusedStreak++;
        dormantProbeRound++;
        nextDormantEndpoint();
        scheduleReconnect(nextDormantDelay());
        return;
      }

      // 防止本地代理吞包导致 CONNECTING 长时间挂起（直连 1.8s / 中转 2.8s 未建连即切换）
      connectTimer = setTimeout(() => {
        if (socket === currentSocket && !opened) {
          try { currentSocket.close(); } catch (_) {}
        }
      }, mode === "native" ? 1800 : 2800);

      currentSocket.onopen = () => {
        if (socket !== currentSocket) return;
        if (connectTimer) {
          clearTimeout(connectTimer);
          connectTimer = null;
        }
        opened = true;
        // 2.5秒握手验证：若多开浏览器的本地代理劫持了 127.0.0.1（假连接成功但未到达 FlowCue），关闭并切换下一通道/端点
        handshakeTimer = setTimeout(() => {
          if (socket === currentSocket && !handshakeVerified) {
            log(`⚠️ 端点 ${wsUrl} (${mode === "relay" ? "后台中转" : "页面直连"}) 握手超时，自动切换下一通道...`);
            try { currentSocket.close(); } catch (_) {}
          }
        }, 2500);

        // 0ms 立即发送 online + ping 完成双向握手（绝不等待后台 getInstanceInfo 超时阻塞握手）
        send({ type: "online", client_id: clientId, email: readEmailCheap(), url: cleanCurrentUrl(), platform: isVidsPage() ? "vids" : "flow" });
        send({ type: "ping", client_id: clientId });

        // 异步读取浏览器唯一 ID，拿到后立即补报一次带 instance_id 的 online
        if (!identity.instance_id) {
          loadIdentity().then(() => {
            if (identity.instance_id && socket === currentSocket && currentSocket.readyState === 1) {
              send({ type: "online", client_id: clientId, email: readEmailCheap(), url: cleanCurrentUrl(), platform: isVidsPage() ? "vids" : "flow" });
            }
          }).catch(() => {});
        }

        // 异步检测插件后台版本（不影响连接建立）
        Promise.race([sendToExtension("getBgVersion", {}), sleep(2000).then(() => null)]).then(r => {
          if (r && r.ext_version) applyExtVersionBadge(r.ext_version);
          if (socket !== currentSocket || currentSocket.readyState !== 1) return;
          const ok = !!(r && r.version);
          if (ok) {
            diagState.bg = r;
            relaySupport = !!r.relay;
          }
          send({ type: "bg_status", client_id: clientId, ok, version: (r && r.version) || "",
                 ext_version: (r && r.ext_version) || "",
                 native_drag: !!(r && r.nativeDrag), error: ok ? "" : String((r && r.error) || "插件后台无响应") });
          if (!ok) log("⚠️ 插件后台不是最新版本，请在扩展管理页点击「刷新」重新加载插件");
        }).catch(() => {});

        // 若首次连接时页面头像 DOM 尚未加载出邮箱，延迟补发一次邮箱识别
        if (!cachedEmail) {
          setTimeout(() => {
            const em = readEmailCheap();
            if (em && socket === currentSocket && currentSocket.readyState === 1) {
              send({ type: "online", client_id: clientId, email: em, url: cleanCurrentUrl(), platform: isVidsPage() ? "vids" : "flow" });
            }
          }, 4000);
        }
      };

      currentSocket.onmessage = (ev) => {
        if (socket !== currentSocket) return;
        let msg;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        handleMessage(msg, wsUrl);
      };

      currentSocket.onclose = (closeEv) => {
        if (connectTimer) {
          clearTimeout(connectTimer);
          connectTimer = null;
        }
        if (handshakeTimer) {
          clearTimeout(handshakeTimer);
          handshakeTimer = null;
        }
        if (socket !== currentSocket) return;
        socket = null;

        if (handshakeVerified) {
          // 软件点击了「停止识别」或软件已关闭 → 回到休眠，移除标题上的 ID 标记
          bridgeActive = false;
          stopBadge();
          log("🔌 已与桌面软件断开，插件回到休眠状态（不影响手动模式）");
          scheduleReconnect(2500);
          return;
        }

        const reason = String((closeEv && closeEv.reason) || "");
        const relayBroken = mode === "relay" && /^relay-|Receiving end|context invalidated|extension-context|url-not-allowed/i.test(reason);
        if (relayBroken) relayBrokenCount++;

        // 第一通道未握手成功 → 仅在需要（已命中中转会话 / 端口被劫持 / 定期 VPN 探活轮次）时才唤醒后台 Service Worker 中转，
        // 避免闲置多开浏览器每几秒唤醒全部后台扩展进程
        const allowFallbackNow = !!fallbackMode && (
          mode === "relay" ||
          opened ||
          inheritedHijack ||
          shouldTryRelayOnDormant
        );
        if (allowFallbackNow) {
          noteConnectFailure(mode, wsUrl, opened ? "未收到 FlowCue 握手" : reason, opened, false);
          reconnectTimer = setTimeout(() => connect(fallbackMode, true, !!(opened || inheritedHijack)), 80);
          return;
        }

        // 同一端点探测完毕仍未连上
        const anyOpened = !!(opened || inheritedHijack);
        refusedStreak++;
        noteConnectFailure(mode, wsUrl, anyOpened ? "已连上端口但未收到 FlowCue 握手" : reason, anyOpened, true);

        if (anyOpened) {
          // 本端点被非 FlowCue 代理劫持 → 快速轮询下一个端点（localhost / [::1] / 8000 / 8765）
          endpointIdx = (endpointIdx + 1) % WS_ENDPOINTS.length;
          scheduleReconnect(400);
        } else {
          dormantProbeRound++;
          nextDormantEndpoint();
          scheduleReconnect(nextDormantDelay());
        }
      };

      currentSocket.onerror = () => { /* onclose 会负责重连与切换通道 */ };
    }

    // 休眠探测时交替尝试「上次成功的通道」和其他备用通道，保证软件开启识别后几秒内就能连上
    function nextDormantEndpoint() {
      if (endpointIdx !== preferredIdx) endpointIdx = preferredIdx;
      else {
        dormantRotate = (dormantRotate + 1) % WS_ENDPOINTS.length;
        if (dormantRotate === preferredIdx) dormantRotate = (dormantRotate + 1) % WS_ENDPOINTS.length;
        endpointIdx = dormantRotate;
      }
    }
    let dormantRotate = preferredIdx;

    function scheduleReconnect(customDelay) {
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      const waitMs = typeof customDelay === "number" ? customDelay : retryDelay;
      reconnectTimer = setTimeout(() => connect(), waitMs);
      if (typeof customDelay !== "number") {
        retryDelay = Math.min(retryDelay * 1.5, MAX_RETRY);
      }
    }

    // 后台版本探测与首轮连接并行执行，绝不阻塞页面直连
    setTimeout(async () => {
      try {
        const r = await Promise.race([sendToExtension("getBgVersion", {}), sleep(2000).then(() => null)]);
        diagState.bg = r || null;
        if (r && r.version) {
          relaySupport = !!r.relay;
          if (r.ext_version) applyExtVersionBadge(r.ext_version);
          log(`插件后台版本=${r.version}，插件版本=${r.ext_version || "未知"}，连接中转=${relaySupport ? "支持" : "不支持（旧版后台）"}`);
        }
      } catch (_) {}
    }, 1000);

    // 用户切回前台标签页时立即快速探测一次，确保休眠退避不影响响应速度
    const wakeUpBridgeOnFocus = () => {
      if (bridgeActive || handshakeVerified || socket || probing) return;
      if (isTabHidden()) return;
      if (Date.now() - lastAttemptAt < 1500) return;
      refusedStreak = Math.min(refusedStreak, 1);
      endpointIdx = preferredIdx;
      scheduleReconnect(250);
    };
    document.addEventListener("visibilitychange", wakeUpBridgeOnFocus);
    window.addEventListener("focus", wakeUpBridgeOnFocus);

    let lastReportedUrl = cleanCurrentUrl();
    const urlWatchTimer = setInterval(() => {
      try {
        if (!bridgeActive || !socket || socket.readyState !== 1) return;
        const curHref = cleanCurrentUrl();
        if (curHref && curHref !== lastReportedUrl) {
          lastReportedUrl = curHref;
          send({
            type: "url_updated",
            client_id: clientId,
            email: cachedEmail || readEmailCheap(),
            url: curHref,
            platform: isVidsPage() ? "vids" : "flow"
          });
        }
      } catch (_) {}
    }, 2000);
    if (typeof urlWatchTimer?.unref === "function") urlWatchTimer.unref();

    // 必须使用 scheduleReconnect 登记到 reconnectTimer，确保窗口获焦提前唤醒时能取消初始 1.5s 定时器，绝不并发建第二条连接！
    window.addEventListener("beforeunload", () => {
      try {
        if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
        if (socket) {
          const closing = socket;
          socket = null;
          closing.close();
        }
      } catch (_) {}
    });
    scheduleReconnect(1500);
  })();

})();
