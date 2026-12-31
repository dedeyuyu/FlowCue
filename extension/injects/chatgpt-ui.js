// injects/chatgpt-ui.js - ChatGPT (https://chatgpt.com/) Image Generation Automation & Hosted Bridge
// Runs in MAIN world alongside flow-proxy.js (which provides __flowDelay / __flowSetKeepAwake)
// Also supports CommonJS import in Node.js unit tests.

(function(rootFactory) {
  const api = rootFactory(typeof window !== "undefined" ? window : globalThis);
  if (typeof module === "object" && module && module.exports) {
    module.exports = api;
  }
  if (typeof window !== "undefined") {
    window.__gptAutomation = api;
    api.bootBrowser();
  }
})(function(globalScope) {
  "use strict";

  const GPT_SCRIPT_VERSION = "2.1.47";
  const DEFAULT_QUOTA_COOLDOWN_HOURS = 24.0;
  const DEFAULT_UPLOAD_TIMEOUT_MS = 180000;
  const MIN_UPLOAD_TIMEOUT_MS = 30000;
  const MAX_UPLOAD_TIMEOUT_MS = 900000;
  const DEFAULT_IMAGE_LOAD_GRACE_MS = 45000;
  const MIN_IMAGE_LOAD_GRACE_MS = 10000;
  const MAX_IMAGE_LOAD_GRACE_MS = 300000;

  function resolveUploadTimeoutMs(rawOrSettings) {
    let raw = rawOrSettings;
    if (raw && typeof raw === "object") {
      if (raw.upload_timeout_ms != null) raw = raw.upload_timeout_ms;
      else if (raw.uploadTimeoutMs != null) raw = raw.uploadTimeoutMs;
      else if (raw.upload_timeout_sec != null) raw = Number(raw.upload_timeout_sec) * 1000;
      else raw = null;
    }
    const n = Number(raw);
    if (!Number.isFinite(n) || n <= 0) return DEFAULT_UPLOAD_TIMEOUT_MS;
    return Math.max(MIN_UPLOAD_TIMEOUT_MS, Math.min(MAX_UPLOAD_TIMEOUT_MS, Math.round(n)));
  }

  function resolveImageLoadGraceMs(rawOrSettings) {
    let raw = rawOrSettings;
    if (raw && typeof raw === "object") {
      if (raw.image_load_grace_ms != null) raw = raw.image_load_grace_ms;
      else if (raw.imageLoadGraceMs != null) raw = raw.imageLoadGraceMs;
      else if (raw.image_load_grace_sec != null) raw = Number(raw.image_load_grace_sec) * 1000;
      else raw = null;
    }
    const n = Number(raw);
    if (!Number.isFinite(n) || n <= 0) return DEFAULT_IMAGE_LOAD_GRACE_MS;
    return Math.max(MIN_IMAGE_LOAD_GRACE_MS, Math.min(MAX_IMAGE_LOAD_GRACE_MS, Math.round(n)));
  }

  function detectImageMimeFromBytes(bytes, headerMime = "") {
    if (!bytes || bytes.length < 12) return "";
    // PNG: 89 50 4E 47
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
    // 排除 HTML/JSON/XML 报错响应
    let i = 0;
    while (i < Math.min(64, bytes.length) && (bytes[i] === 32 || bytes[i] === 9 || bytes[i] === 10 || bytes[i] === 13)) i++;
    if (i < bytes.length && (bytes[i] === 60 || bytes[i] === 123)) return "";
    const hm = String(headerMime || "").split(";")[0].trim().toLowerCase();
    if (hm.startsWith("image/")) return hm;
    return "";
  }

  function arrayBufferToImageDataUrl(buf, headerMime = "") {
    if (!buf) return null;
    const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
    if (bytes.length < 100) return null;
    const mime = detectImageMimeFromBytes(bytes, headerMime);
    if (!mime) return null;
    const b64Encode = typeof btoa === "function"
      ? (u8) => {
          let bin = "";
          const CHUNK = 0x8000;
          for (let i = 0; i < u8.length; i += CHUNK) {
            bin += String.fromCharCode.apply(null, u8.subarray(i, i + CHUNK));
          }
          return btoa(bin);
        }
      : (u8) => Buffer.from(u8.buffer, u8.byteOffset, u8.byteLength).toString("base64");
    const ext = mime === "image/jpeg" ? "jpg" : (mime === "image/webp" ? "webp" : (mime === "image/gif" ? "gif" : "png"));
    return {
      dataUrl: `data:${mime};base64,${b64Encode(bytes)}`,
      mime,
      ext,
      size: bytes.length,
    };
  }

  // ──────────────────────────────────────────────────────────────
  // 1. 纯文本 & DOM 异常检测工具（可在 Node 单元测试中直接调用）
  // ──────────────────────────────────────────────────────────────
  const HUMAN_CHECK_RE = /Just a moment|请验证您是真人|Verify you are human|确认您是真人|人机验证/i;
  const HUMAN_CHECK_SEL = 'iframe[src*="challenges.cloudflare.com"], #challenge-form, #cf-challenge-running, .cf-turnstile';
  const TOO_LONG_RE = /消息过长|message (is )?too long|too long.*message/i;

  const UPLOAD_QUOTA_WORDS = [
    "已达到上传上限", "达到文件上传上限", "达到上传限制", "超出上传上限", "上传次数已满", "上传配额",
    "你已达到文件附件数量限制", "已达到文件附件数量限制", "达到文件附件数量限制",
    "文件附件数量限制", "附件数量限制", "文件附件限制", "附件上限", "文件上传数量限制",
    "升级订阅即可立即添加更多文件",
    "file upload limit", "upload limit reached", "reached your upload limit", "reached the file upload limit",
    "file attachment limit", "attachment limit", "reached your file attachment limit",
    "reached the file attachment limit", "maximum number of file attachments",
    "upgrade to add more files", "upgrade your plan to add more files"
  ];

  const UPLOAD_FAIL_WORDS = [
    "上传未成功", "上传失败", "无法上传", "已达到上传上限", "达到文件上传上限", "达到上传限制",
    "文件附件数量限制", "附件数量限制", "文件附件限制",
    "Upload failed", "upload failed", "Failed to upload", "file upload limit", "upload limit reached",
    "file attachment limit", "attachment limit"
  ];

  const REFUSE_KEYWORDS = [
    "违反我们的内容政策", "违反了我们的内容政策", "违反了内容政策", "违反了我们的使用政策",
    "违反了关于", "可能违反了", "违反了相关政策", "违反了规则", "违反规则",
    "不符合我们的内容政策", "不符合内容政策", "不符合安全政策", "不符合使用政策",
    "防护限制", "内容限制", "安全限制", "政策限制",
    "青少年与儿童形象适当描绘", "关于青少年与儿童形象", "儿童形象适当描绘", "适当描绘的防护限制",
    "如果你认为此判断有误", "请重试或修改提示语",
    "内容政策", "我们的安全系统", "被我们的安全系统",
    "无法生成这张图片", "不能生成这张图片", "无法处理这张图片", "无法处理您上传的图片",
    "上传的图片违反", "图片违反了", "非常抱歉，生成的图片", "抱歉，我无法生成",
    "无法为您生成", "无法满足此请求", "无法完成此请求",
    "violates our content policies", "violates our content", "violate our content",
    "violates our usage", "violates our policies", "against our content policy",
    "doesn't follow our content policy", "does not follow our content policy",
    "content policy", "content guidelines", "usage policies", "our safety system", "by our safety system", "safety policies",
    "safety restrictions", "protective restrictions",
    "safety guardrail", "safety guardrails", "content guardrail", "content guardrails",
    "policy guardrail", "policy guardrails", "our guardrails", "violates our guardrails", "violate our guardrails",
    "depiction of minors", "depictions of minors", "appropriate depiction", "please modify your prompt", "try modifying your prompt",
    "i cannot generate this image", "i cannot generate the image", "i cannot generate that image",
    "cannot generate this image", "cannot generate the image", "cannot generate that image",
    "i can't generate this image", "i can't generate the image", "i can't generate that image",
    "can't generate this image", "can't generate that image",
    "unable to generate this image", "unable to generate the image", "unable to generate that image",
    "can't create this image", "unable to create this image", "unable to process this image",
    "can't fulfill this request", "cannot fulfill this request"
  ];

  const HARD_ACCOUNT_ANOMALY_REASONS = new Set([
    "quota_exceeded",
    "upload_quota_exceeded",
    "upload_limit",
    "human_check",
    "logged_out",
    "not_logged_in",
    "auth_expired",
    "consecutive_failures",
  ]);

  // 内容防护/政策拒画或单条提示词过长属于单任务触发的合规跳过，绝不计入浏览器连败，绝不停止或冷却健康浏览器
  const SKIP_ONLY_TASK_REASONS = new Set([
    "content_refusal",
    "message_too_long",
  ]);

  const QUOTA_IMAGE_WORDS = ["图片", "图像", "生成图片", "创建图片", "图片生成", "image", "images", "dall-e", "dalle"];
  const QUOTA_LIMIT_WORDS = [
    "上限", "配额", "额度", "已满", "用完", "已用尽", "过多", "稍后再试",
    "次数限制", "频率限制", "速率限制", "使用限制", "额度限制", "配额限制", "生成限制", "请求限制", "每日限制", "数量限制",
    "limit", "quota", "maximum", "too many", "rate limit", "try again later"
  ];
  const ZERO_IMAGE_QUOTA_WITH_TIME_ZH_RE = /(\d{1,2}[:：]\d{2})\s*前(?:还)?可(?:以)?(?:生成|创建)\s*0\s*张(?:图像|图片)/i;
  const ZERO_IMAGE_QUOTA_ZH_RE = /(?:(?:还)?可(?:以)?(?:生成|创建)|剩余)\s*0\s*张(?:图像|图片)/i;
  const ZERO_IMAGE_QUOTA_EN_RE = /(?:\b0\s+(?:more\s+)?images?\s+(?:remaining|left)(?:\s+(?:until|before)\s+(\d{1,2}[:：]\d{2}(?:\s*[AP]M)?))?|(?:can|may)\s+(?:create|generate)\s+0\s+(?:more\s+)?images?(?:\s+(?:until|before)\s+(\d{1,2}[:：]\d{2}(?:\s*[AP]M)?))?|(?:until|before)\s+(\d{1,2}[:：]\d{2}(?:\s*[AP]M)?).{0,25}\b0\s+(?:more\s+)?images?)/i;
  const POLICY_GUARDRAIL_RE = /防护限制|内容限制|安全限制|政策限制|年龄限制|青少年与儿童形象适当描绘|关于青少年与儿童形象|适当描绘的防护限制|如果你认为此判断有误|请重试或修改提示语|可能违反了|违反(?:了)?(?:关于|我们|相关)?(?:内容|使用|安全)?(?:政策|规则|指南)?|content polic|usage polic|our safety system|safety restrictions|(?:safety|content|policy|our)\s+guardrails?|depictions?\s+of\s+minors|appropriate\s+depiction/i;
  const EXPLICIT_QUOTA_SIGNAL_RE = /没有配额|无配额|配额|额度|上限|用完|用尽|已满|不够用?|次数不够|次数限制|频率限制|速率限制|生成限制|每日限制|文件附件(?:数量)?限制|附件数量限制|上传数量限制|(?:还可|可以|可|剩余)(?:生成|创建)?\s*0\s*张(?:图像|图片)|\b0\s+(?:more\s+)?images?\s+(?:remaining|left)|quota|rate limit|free plan limit|usage cap|image (?:creation|generation) limit|file attachment limit|attachment limit|upgrade (?:your plan )?to add more files|too many requests|resets?\s+(?:in|at)\s+\d+|重置时间|重置为|请于\s*\d{1,2}[:：]\d{2}/i;
  const QUOTA_RESET_RE = /重置时间|重置为|请于\s*\d{1,2}[:：]\d{2}|resets?\s+(?:in|at)\s+\d+/i;
  const MODEL_FALLBACK_NOTICE_RE = /回复将使用另一个模型|将使用另一个模型|使用另一个模型继续|切换(?:至|到)[^\n]{0,20}模型|已切换(?:至|到)[^\n]{0,20}模型|responses?\s+will\s+use\s+another\s+model|using\s+another\s+model\s+until|switched\s+to\s+[^\n]{0,30}model/i;
  const EXPLICIT_IMAGE_OR_UPLOAD_QUOTA_RE = /(?:图片|图像|绘图|画图|生图|附件|上传|\b(?:images?|dall-?e|attachments?|uploads?)\b|file\s+upload)/i;
  const NON_IMAGE_MODEL_LIMIT_RE = /(?:\bGPT-[0-9]+(?:\.[0-9]+)?[a-z-]*\b|\bo[134](?:-mini|-pro)?\b|深度思考|深度研究|\bdeep\s+research\b|语音模式|\bvoice\s+mode\b)/i;
  const POSITIVE_REMAINING_IMAGE_RE = /(?:还可(?:以)?|可以|剩余)\s*[1-9]\d*\s*张(?:图像|图片)|\b[1-9]\d*\s+(?:more\s+)?images?\s+(?:remaining|left)\b/i;
  const UPSELL_BENEFIT_RE = /(?:升级|订阅|开通|购买).{0,14}(?:获得|享受|解锁|提升|获取|享|可享).{0,14}(?:更多|更高|无限|更大|额外)|(?:更高|更多|无限|更大|额外)(?:的)?(?:使用)?(?:上限|额度|配额|限制|次数)|(?:upgrade|subscribe|get\s+plus|get\s+pro|go\s+plus).{0,30}(?:higher|more|unlimited|extra|increased).{0,25}(?:limits?|quotas?|images?|messages?|uploads?|caps?)|\b(?:higher|more|unlimited|increased|no)\s+(?:daily\s+)?(?:image\s+|usage\s+)?(?:limits?|quotas?|caps?)\b/i;
  const HARD_EXHAUSTED_VERB_RE = /已达(?:到)?|超出|超过|用完|用尽|已满|耗尽|没有配额|无配额|配额不足|额度不足|配额不够用?|额度不够用?|次数不够用?|账号不够用?|触及|剩余\s*0|\b(?:reached|hit)\s+(?:your|the)\b|\bexceeded\b|\bout\s+of\s+quota\b|\bno\s+quota\b|\bnot\s+enough\s+(?:quota|credits?|usage)\b|\bexhausted\b|\btoo\s+many\s+requests\b|\brate\s+limit/i;
  const QUOTA_RESET_CONTEXT_RE = /已达(?:到)?|(?:^|[^未没不已])达到|上限|配额|额度|限制|用完|用尽|已满|耗尽|不够用?|0\s*张|次数|\blimit(?:ed|s)?\b|\bquota\b|\bcap\b|\btoo\s+many\b/i;
  const EXPLICIT_ZH_QUOTA_RE = /没有配额|无配额|配额已用完|配额用完|配额用尽|配额不足|配额不够用?|配额已满|配额耗尽|达到配额|额度已用完|额度用完|额度用尽|额度不足|额度不够用?|额度已满|额度耗尽|次数已用完|次数用尽|次数不足|次数不够用?|账号(?:额度|配额|次数)?不够用?|免费(?:版|套餐|账户|账号)?[^，。,\n]{0,14}(?:上限|用完|用尽|不够用?|不足)|(?:已达(?:到)?|(?:^|[^未没不已])达到)[^，,]{0,20}(?:上限|配额|额度|次数限制|频率限制|速率限制|额度限制|配额限制|生成限制|使用限制|请求限制|每日限制)|(?:^|[^未没不])超出(?:了)?[^，,]{0,16}(?:上限|配额|额度|限制)/;
  const QUOTA_IMAGE_WORD_RE = /图片|图像|生图|绘图|画图|\b(?:images?|dall-?e)\b/i;
  const IMAGE_QUOTA_EXHAUSTED_RE = /(?:已达(?:到)?|(?:^|[^未没不已])达到|(?:^|[^未没不])(?:超出|超过)|用完|用尽|已满|耗尽|没有|无|不足|不够用?|触及|暂不可|无法继续|不能再).{0,16}(?:上限|配额|额度|次数限制|频率限制|速率限制|生成限制|使用限制|每日限制|数量限制|次数)|(?:上限|配额|额度|次数).{0,8}(?:已达|已满|用完|用尽|耗尽|不足|不够用?|归零)|(?:无法|不能)(?:继续|再)(?:生成|创建)(?:更多)?(?:图片|图像)|\bimages?\s+(?:creation|generation)\s+(?:limit|cap|quota)\b|\b(?:limit|cap|quota)\s+(?:on|for)\s+(?:generating\s+|creating\s+)?(?:more\s+)?images?\b|\b(?:reached|hit|exceeded)\s+(?:your|the)\s+[^.\n]{0,35}\b(?:limit|cap|quota|maximum)\b|\b(?:no|out\s+of|exhausted|not\s+enough)\s+(?:more\s+)?(?:image\s+)?(?:quota|credits?|limit)\b|\btoo\s+many\s+(?:requests?|images?)\b|\brate\s+limit(?:ed|\s+exceeded)?\b|\bmaximum\s+(?:number\s+of\s+)?images?\s+(?:reached|exceeded|generated|created)\b/i;
  const EXPLICIT_EN_QUOTA_RE = /\bno\s+quota\b|\bout\s+of\s+quota\b|\bnot\s+enough\s+(?:quota|credits?|usage)\b|\bquota\s+(?:exceeded|reached|exhausted|depleted)\b|\b(?:reached|hit)\s+(?:your|the)\s+[^.\n]{0,40}\b(?:limit|cap|quota)\b|\bimage\s+(?:creation|generation)\s+(?:limit|cap|quota)\b|\bfree\s+plan\s+limit\b|\btoo\s+many\s+requests\b|\brate\s+limit(?:\s+exceeded|ed)\b|\busage\s+cap\b/i;

  const COMPOSER_SEL = '#prompt-textarea, form [contenteditable="true"][role="textbox"], div.ProseMirror[contenteditable="true"], [contenteditable="true"][role="textbox"]';
  const USER_TURN_SEL =
    '[data-user-message-bubble], [data-message-author-role="user"], article[data-turn="user"], [data-turn="user"], [data-testid*="user-message"]';
  const ASSISTANT_TURN_SEL =
    '[data-conversation-role="assistant"], [data-message-author-role="assistant"], article[data-turn="assistant"], [data-turn="assistant"], [data-content-search-unit-key$=":assistant"]';
  const LOGIN_SEL = '[data-testid="login-button"], [data-testid="signup-button"], [data-testid="welcome-login-button"], [data-testid="modal-login-button"]';
  const LOGGED_IN_PROFILE_SEL = '[data-testid="profile-button"], [data-testid="accounts-profile-button"], button[aria-label*="打开个人资料"], button[aria-label*="Open profile"]';
  const TOOLTIP_OVERLAY_SEL = '[role="tooltip"], [data-radix-popper-content-wrapper], [data-state="delayed-open"], [data-state="instant-open"], [data-state="open"][role="tooltip"]';
  const NEW_CHAT_SELS = [
    '[data-testid="create-new-chat-button"]',
    '[data-testid="sidebar-new-chat-button"]',
    'button[aria-label*="新聊天"]',
    'button[aria-label*="New chat"]',
    'a[aria-label*="新聊天"]',
    'a[aria-label*="New chat"]',
    'a[href="/"]'
  ];
  const SEND_BTN_SELS = [
    '[data-testid="send-button"]',
    '#composer-submit-button',
    'form button[type="submit"][aria-label*="发送"]',
    'form button[type="submit"][aria-label*="Send"]',
    'button[aria-label*="发送"]',
    'button[aria-label*="Send"]',
    'form button#send'
  ];
  const STOP_BTN_SEL =
    '#stop, [data-testid="stop-button"], [data-testid*="stop-button"], button[data-testid*="stop"], ' +
    'button[aria-label*="停止"], button[aria-label*="Stop"], button[aria-label*="中断"], ' +
    'button[aria-label*="取消生成"], button[aria-label*="Cancel"]';
  const LOADING_SEL =
    '[data-testid="image-gen-loading-game-board"], [data-testid*="image-gen-loading"], ' +
    '[data-testid*="loading"], [role="progressbar"], [aria-busy="true"]';
  const NON_GEN_LOADING_SCOPE_SEL =
    'nav, aside, header, #flowcue-gpt-panel, #flowcue-gpt-fab, form, [data-composer-attachments], [role="menu"], [role="menubar"]';
  const NON_GEN_STOP_SCOPE_SEL =
    'nav, aside, header, #flowcue-gpt-panel, #flowcue-gpt-fab, [data-composer-attachments], [role="dialog"], [aria-modal="true"], [role="menu"], [role="menubar"]';
  const GENERATING_TEXT_RE =
    /正在创建图片|正在创建图像|正在生成图片|正在生成图像|图片生成中|图像生成中|正在生成|正在思考|思考中|处理中|开始生成|Creating image|Generating image|Getting started|Thinking\.\.\.|Working on/i;
  const IMAGE_CREATED_TEXT_RE =
    /图片生成成功|图像生成成功|图片已生成|图像已生成|图像已创建|图片已创建|已生成.{0,30}(?:图|图片|图像|画面|剧照|照片)|Image created|Image generated|Here(?:'s| is) (?:the|your) (?:generated )?image|I(?:'ve| have) (?:created|generated) (?:the|your) image/i;
  const ACTION_BAR_SEL =
    '[data-testid="copy-turn-action-button"], [data-testid="good-response-turn-action-button"], ' +
    '[data-testid="bad-response-turn-action-button"], button[aria-label="复制"], button[aria-label="Copy"], ' +
    'button[aria-label*="重新生成"], button[aria-label*="Regenerate"], button[aria-label*="重试"]';

  function _bodyText(doc) {
    try {
      return String((doc && doc.body && (doc.body.innerText || doc.body.textContent)) || "");
    } catch (_) {
      return "";
    }
  }

  function isHumanCheck(doc) {
    if (!doc) return false;
    try {
      if (doc.querySelector && doc.querySelector(HUMAN_CHECK_SEL)) return true;
    } catch (_) {}
    const txt = _bodyText(doc);
    return HUMAN_CHECK_RE.test(txt);
  }

  const EN_MONTH_MAP = {
    jan: 1, january: 1,
    feb: 2, february: 2,
    mar: 3, march: 3,
    apr: 4, april: 4,
    may: 5,
    jun: 6, june: 6,
    jul: 7, july: 7,
    aug: 8, august: 8,
    sep: 9, sept: 9, september: 9,
    oct: 10, october: 10,
    nov: 11, november: 11,
    dec: 12, december: 12,
  };

  function _parseClockParts(clockStr) {
    const raw = String(clockStr || "").trim().replace("：", ":");
    const m = /^(\d{1,2}):(\d{2})(?:\s*([AP]M))?$/i.exec(raw);
    if (!m) return null;
    let hh = Number(m[1]);
    const mm = Number(m[2]);
    const ap = (m[3] || "").toUpperCase();
    if (ap === "PM" && hh < 12) hh += 12;
    if (ap === "AM" && hh === 12) hh = 0;
    if (hh < 0 || hh > 23 || mm < 0 || mm > 59) return null;
    return { hh, mm };
  }

  function _computeCooldownFromClockTime(clockStr, nowDate = new Date()) {
    const parts = _parseClockParts(clockStr);
    if (!parts) return null;
    const { hh, mm } = parts;

    const baseDate = nowDate instanceof Date ? nowDate : new Date(nowDate ?? Date.now());
    const nowMs = baseDate.getTime();
    const target = new Date(nowMs);
    target.setHours(hh, mm, 0, 0);
    // 若该时间点已过（或就在 2 分钟内），顺延至次日同一时刻（符合 ChatGPT 24 小时滚动计时）
    if (target.getTime() <= nowMs + 2 * 60 * 1000) {
      target.setDate(target.getDate() + 1);
    }
    // 加 5 分钟安全缓冲，避免刚好卡点解锁失败
    const untilMs = target.getTime() + 5 * 60 * 1000;
    const hours = Math.max(0.15, Math.min(48.0, (untilMs - nowMs) / 3600000));
    return {
      resetTime: `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`,
      cooldownUntilTs: Math.round(untilMs / 1000),
      cooldownHours: Math.round(hours * 100) / 100,
    };
  }

  function _computeCooldownFromMonthDayClock(month, day, clockStr, nowDate = new Date()) {
    const mo = Number(month);
    const dy = Number(day);
    const parts = _parseClockParts(clockStr);
    if (!parts || !Number.isInteger(mo) || !Number.isInteger(dy) || mo < 1 || mo > 12 || dy < 1 || dy > 31) {
      return null;
    }
    const { hh, mm } = parts;
    const baseDate = nowDate instanceof Date ? nowDate : new Date(nowDate ?? Date.now());
    const nowMs = baseDate.getTime();
    let year = baseDate.getFullYear();
    let target = new Date(year, mo - 1, dy, hh, mm, 0, 0);
    if (target.getMonth() !== mo - 1 || target.getDate() !== dy) return null;
    // 跨年处理（例如 12月31日 提示 1月1日 22:01 后重试）
    if (target.getTime() < nowMs - 12 * 3600 * 1000) {
      const nextYearTarget = new Date(year + 1, mo - 1, dy, hh, mm, 0, 0);
      if (nextYearTarget.getMonth() === mo - 1 && nextYearTarget.getDate() === dy) {
        target = nextYearTarget;
      }
    }
    // 加 5 分钟安全缓冲，避免刚好卡点解锁仍受限
    const untilMs = Math.max(nowMs + 9 * 60 * 1000, target.getTime() + 5 * 60 * 1000);
    const hours = Math.max(0.15, Math.min(48.0, (untilMs - nowMs) / 3600000));
    const hhStr = String(hh).padStart(2, "0");
    const mmStr = String(mm).padStart(2, "0");
    return {
      resetTime: `${mo}月${dy}日 ${hhStr}:${mmStr}`,
      cooldownUntilTs: Math.round(untilMs / 1000),
      cooldownHours: Math.round(hours * 100) / 100,
    };
  }

  function _computeCooldownFromRelativeDuration(hours, minutes, nowDate = new Date()) {
    const h = Math.max(0, Number(hours) || 0);
    const m = Math.max(0, Number(minutes) || 0);
    const totalMin = Math.round(h * 60 + m);
    if (!Number.isFinite(totalMin) || totalMin <= 0 || totalMin > 72 * 60) return null;
    const baseDate = nowDate instanceof Date ? nowDate : new Date(nowDate ?? Date.now());
    const nowMs = baseDate.getTime();
    // 加 5 分钟安全缓冲
    const untilMs = nowMs + (totalMin + 5) * 60 * 1000;
    const target = new Date(nowMs + totalMin * 60 * 1000);
    const mo = target.getMonth() + 1;
    const dy = target.getDate();
    const hhStr = String(target.getHours()).padStart(2, "0");
    const mmStr = String(target.getMinutes()).padStart(2, "0");
    const sameDay = target.getFullYear() === baseDate.getFullYear()
      && target.getMonth() === baseDate.getMonth()
      && target.getDate() === baseDate.getDate();
    const effHours = Math.max(0.15, Math.min(48.0, (untilMs - nowMs) / 3600000));
    return {
      resetTime: sameDay ? `${hhStr}:${mmStr}` : `${mo}月${dy}日 ${hhStr}:${mmStr}`,
      cooldownUntilTs: Math.round(untilMs / 1000),
      cooldownHours: Math.round(effHours * 100) / 100,
    };
  }

  function _computeCooldownFromTomorrowClock(clockStr, periodHint = "", nowDate = new Date()) {
    const parts = _parseClockParts(clockStr);
    if (!parts) return null;
    let { hh, mm } = parts;
    const p = String(periodHint || "").trim();
    if ((p === "下午" || p === "晚上" || p === "傍晚") && hh >= 1 && hh < 12) hh += 12;
    if ((p === "凌晨" || p === "早上") && hh === 12) hh = 0;
    const baseDate = nowDate instanceof Date ? nowDate : new Date(nowDate ?? Date.now());
    const nowMs = baseDate.getTime();
    const target = new Date(nowMs);
    target.setDate(target.getDate() + 1);
    target.setHours(hh, mm, 0, 0);
    const untilMs = target.getTime() + 5 * 60 * 1000;
    const effHours = Math.max(0.15, Math.min(48.0, (untilMs - nowMs) / 3600000));
    const mo = target.getMonth() + 1;
    const dy = target.getDate();
    return {
      resetTime: `${mo}月${dy}日 ${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`,
      cooldownUntilTs: Math.round(untilMs / 1000),
      cooldownHours: Math.round(effHours * 100) / 100,
    };
  }

  const RESET_REL_ZH_RE = /(\d{1,2})\s*(?:个)?小时(?:\s*(?:零|又)?\s*(\d{1,2})\s*分钟?)?(?:\s*(?:后|之后))?(?:\s*(?:重试|再试|重置|恢复|可用|继续))?|(\d{1,3})\s*分钟(?:\s*(?:后|之后))(?:\s*(?:重试|再试|重置|恢复|可用|继续))?/i;
  const RESET_REL_EN_RE = /(?:in|after)\s+(\d{1,2})\s*(?:hours?|hrs?)(?:\s*(?:and|,)?\s*(\d{1,2})\s*(?:minutes?|mins?))?|(?:in|after)\s+(\d{1,3})\s*(?:minutes?|mins?)/i;
  const RESET_TOMORROW_ZH_RE = /(?:明天|明日|次日)\s*(上午|下午|晚上|傍晚|凌晨|早上)?\s*(\d{1,2}[:：]\d{2})/i;
  const RESET_TOMORROW_EN_RE = /tomorrow(?:\s+at)?\s+(\d{1,2}[:：]\d{2}(?:\s*[AP]M)?)/i;
  const RESET_ZH_PERIOD_CLOCK_RE = /(?:或在|在|请于|于|至|到|重置时间为|重置为)\s*(上午|下午|晚上|傍晚|凌晨|早上)?\s*(\d{1,2}[:：]\d{2})|(上午|下午|晚上|傍晚|凌晨|早上)?\s*(\d{1,2}[:：]\d{2})\s*(?:前|后|之后)\s*(?:重试|再试|重置|恢复|还可|可以|可继续|再生成)/i;

  function extractQuotaResetInfo(text, nowDate = new Date()) {
    const raw = String(text || "").replace(/\s+/g, " ").trim();
    if (!raw) return null;
    const baseDate = nowDate instanceof Date ? nowDate : new Date(nowDate ?? Date.now());

    // 1) 明确月日 + 时刻（中/英）
    const mZhDt = UPLOAD_RESET_ZH_DATE_TIME_RE.exec(raw);
    if (mZhDt) {
      const mo = mZhDt[1] || mZhDt[4];
      const dy = mZhDt[2] || mZhDt[5];
      const clk = mZhDt[3] || mZhDt[6];
      const r = _computeCooldownFromMonthDayClock(mo, dy, clk, baseDate);
      if (r) return r;
    }
    const mEnDt = UPLOAD_RESET_EN_DATE_TIME_RE.exec(raw);
    if (mEnDt) {
      const mo = EN_MONTH_MAP[String(mEnDt[1] || "").toLowerCase()];
      if (mo) {
        const r = _computeCooldownFromMonthDayClock(mo, mEnDt[2], mEnDt[3], baseDate);
        if (r) return r;
      }
    }

    // 2) 明天/次日 + 时刻（中/英）
    const mTomZh = RESET_TOMORROW_ZH_RE.exec(raw);
    if (mTomZh) {
      const r = _computeCooldownFromTomorrowClock(mTomZh[2], mTomZh[1] || "", baseDate);
      if (r) return r;
    }
    const mTomEn = RESET_TOMORROW_EN_RE.exec(raw);
    if (mTomEn) {
      const r = _computeCooldownFromTomorrowClock(mTomEn[1], "", baseDate);
      if (r) return r;
    }

    // 3) 相对时长（"3 小时 20 分钟后" / "in 5 hours" / "in 45 minutes"）
    const mRelZh = RESET_REL_ZH_RE.exec(raw);
    if (mRelZh) {
      const hrs = mRelZh[1] ? Number(mRelZh[1]) : 0;
      const mins = mRelZh[2] ? Number(mRelZh[2]) : (mRelZh[3] ? Number(mRelZh[3]) : 0);
      const r = _computeCooldownFromRelativeDuration(hrs, mins, baseDate);
      if (r) return r;
    }
    const mRelEn = RESET_REL_EN_RE.exec(raw);
    if (mRelEn) {
      const hrs = mRelEn[1] ? Number(mRelEn[1]) : 0;
      const mins = mRelEn[2] ? Number(mRelEn[2]) : (mRelEn[3] ? Number(mRelEn[3]) : 0);
      const r = _computeCooldownFromRelativeDuration(hrs, mins, baseDate);
      if (r) return r;
    }

    // 4) 仅时刻（含 中文 上午/下午/晚上 修饰 或 英文 AM/PM）
    const mZhClk = RESET_ZH_PERIOD_CLOCK_RE.exec(raw);
    if (mZhClk) {
      const period = mZhClk[1] || mZhClk[3] || "";
      let clk = mZhClk[2] || mZhClk[4] || "";
      const pts = _parseClockParts(clk);
      if (pts) {
        let { hh, mm } = pts;
        if ((period === "下午" || period === "晚上" || period === "傍晚") && hh >= 1 && hh < 12) hh += 12;
        if ((period === "凌晨" || period === "早上") && hh === 12) hh = 0;
        const r = _computeCooldownFromClockTime(`${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`, baseDate);
        if (r) return r;
      }
    }
    const mClk = UPLOAD_RESET_CLOCK_ONLY_RE.exec(raw);
    if (mClk) {
      const clk = mClk[1] || mClk[2] || "";
      const r = _computeCooldownFromClockTime(clk, baseDate);
      if (r) return r;
    }
    return null;
  }

  const UPLOAD_QUOTA_FALLBACK_RE = /已达(?:到)?[^\n。！]{0,12}(?:文件)?附件[^\n。！]{0,10}(?:数量)?限制|reached\s+(?:your|the)\s+(?:file\s+)?attachment\s+limit/i;
  const UPLOAD_RESET_ZH_DATE_TIME_RE = /(?:(?:或在|在|请于|于|至)\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日[^\d]{0,10}(\d{1,2}[:：]\d{2})(?:\s*(?:后|之后)?\s*(?:重试|再试|重置|恢复))?|(\d{1,2})\s*月\s*(\d{1,2})\s*日[^\d]{0,10}(\d{1,2}[:：]\d{2})\s*(?:后|之后)?\s*(?:重试|再试|重置|恢复))/i;
  const UPLOAD_RESET_EN_DATE_TIME_RE = /(?:try again\s+(?:after|at)|after|until|resets?\s+(?:at|on))\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,|\s+at)?\s+(\d{1,2}[:：]\d{2}(?:\s*[AP]M)?)/i;
  const UPLOAD_RESET_CLOCK_ONLY_RE = /(?:(?:或在|在|请于|于)\s*(\d{1,2}[:：]\d{2})\s*(?:后|之后)?(?:重试|再试|重置|恢复)|(?:try again\s+(?:after|at)|after|until|resets?\s+at)\s+(\d{1,2}[:：]\d{2}(?:\s*[AP]M)?))/i;

  function extractUploadQuotaLimitInfo(text, nowDate = new Date()) {
    const raw = String(text || "").replace(/\s+/g, " ").trim();
    if (!raw) return null;
    const low = raw.toLowerCase();
    let matchedKw = "";
    let matchIdx = -1;
    for (const kw of UPLOAD_QUOTA_WORDS) {
      const idx = low.indexOf(kw.toLowerCase());
      if (idx >= 0) {
        matchedKw = kw;
        matchIdx = idx;
        break;
      }
    }
    if (!matchedKw) {
      const mFb = UPLOAD_QUOTA_FALLBACK_RE.exec(raw);
      if (mFb) {
        matchedKw = mFb[0];
        matchIdx = mFb.index;
      }
    }
    if (!matchedKw) return null;

    const localWindow = matchIdx >= 0
      ? raw.slice(Math.max(0, matchIdx - 80), Math.min(raw.length, matchIdx + matchedKw.length + 140))
      : raw;
    const baseDate = nowDate instanceof Date ? nowDate : new Date(nowDate ?? Date.now());
    const parsed = extractQuotaResetInfo(localWindow, baseDate);

    const nowSec = Math.round(baseDate.getTime() / 1000);
    const resetTime = parsed ? parsed.resetTime : "";
    const cooldownHours = parsed ? parsed.cooldownHours : DEFAULT_QUOTA_COOLDOWN_HOURS;
    const cooldownUntilTs = parsed ? parsed.cooldownUntilTs : (nowSec + Math.round(DEFAULT_QUOTA_COOLDOWN_HOURS * 3600));
    const message = resetTime
      ? `参考图上传/文件附件已达上限（${matchedKw}，冷却至 ${resetTime}）`
      : `参考图上传/文件附件已达上限（${matchedKw}，未给出解锁时间，按当前起冷却 24 小时）`;

    return {
      exhausted: true,
      snippet: matchedKw,
      message,
      resetTime,
      cooldownHours,
      cooldownUntilTs,
    };
  }

  function extractZeroImageQuotaInfo(text, nowDate = new Date()) {
    const raw = String(text || "").replace(/\s+/g, " ").trim();
    if (!raw) return null;

    let resetClock = "";
    let snippet = "";
    const mZhTime = ZERO_IMAGE_QUOTA_WITH_TIME_ZH_RE.exec(raw);
    if (mZhTime) {
      resetClock = mZhTime[1].replace("：", ":");
      snippet = mZhTime[0];
    } else {
      const mZh = ZERO_IMAGE_QUOTA_ZH_RE.exec(raw);
      if (mZh) {
        snippet = mZh[0];
      } else {
        const mEn = ZERO_IMAGE_QUOTA_EN_RE.exec(raw);
        if (mEn) {
          resetClock = String(mEn[1] || mEn[2] || mEn[3] || "").replace("：", ":");
          snippet = mEn[0];
        }
      }
    }
    if (!snippet) return null;

    const baseDate = nowDate instanceof Date ? nowDate : new Date(nowDate ?? Date.now());
    const parsed = resetClock ? _computeCooldownFromClockTime(resetClock, baseDate) : null;
    const nowSec = Math.round(baseDate.getTime() / 1000);
    const cooldownHours = parsed ? parsed.cooldownHours : 24.0;
    const cooldownUntilTs = parsed ? parsed.cooldownUntilTs : nowSec + 24 * 3600;
    const resetTime = parsed ? parsed.resetTime : resetClock;
    const message = resetTime
      ? `${snippet}（ChatGPT 24h 图像配额已耗尽，冷却至 ${resetTime}）`
      : `${snippet}（ChatGPT 图像生成配额已耗尽，冷却 24 小时）`;

    return {
      exhausted: true,
      snippet,
      message,
      resetTime,
      cooldownHours,
      cooldownUntilTs,
    };
  }

  function detectChatGptLoginState(doc) {
    if (!doc || !doc.querySelector) return { loggedIn: null, reason: "" };
    try {
      const href = String((doc.location && doc.location.href) || (typeof location !== "undefined" && location.href) || "").toLowerCase();
      if (/\/auth\/(?:login|signup)|auth\.openai\.com/i.test(href)) {
        return { loggedIn: false, reason: "当前处于 ChatGPT 登录认证页面" };
      }

      // 0) ChatGPT 新版 Octane / unauth-mweb 服务端直出属性（零延迟、多语言通用、不受窗口宽度或游客输入框影响！）
      const htmlEl = doc.documentElement;
      if (htmlEl && typeof htmlEl.getAttribute === "function") {
        const retryOwner = String(htmlEl.getAttribute("data-conversation-retry-owner") || "");
        if (/"mode"\s*:\s*"anonymous"/i.test(retryOwner)) {
          return { loggedIn: false, reason: "ChatGPT 处于匿名游客模式（未登录）" };
        }
        const octaneCss =
          String(htmlEl.getAttribute("data-octane-conversation-route-stylesheets") || "") +
          " " +
          String(htmlEl.getAttribute("data-octane-content-reference-stylesheet") || "");
        if (/\/unauth-(?:m?web)\//i.test(octaneCss)) {
          return { loggedIn: false, reason: "ChatGPT 未登录游客页面（unauth）" };
        }
      }

      const explicitLogin = doc.querySelector(LOGIN_SEL);
      if (explicitLogin && isElementVisible(explicitLogin)) {
        const txt = String(explicitLogin.innerText || explicitLogin.textContent || "").trim();
        return { loggedIn: false, reason: txt ? `页面显示「${txt}」按钮（未登录）` : "检测到 ChatGPT 登录按钮（未登录）" };
      }

      const hasProfile = (() => {
        try {
          const p = doc.querySelector(LOGGED_IN_PROFILE_SEL);
          if (p && isElementVisible(p)) return true;
        } catch (_) {}
        return false;
      })();

      // 新版未登录页面中，「创建图像 / 添加文件」按钮带「登录后使用」提示或内置 mobile-auth-dialog
      if (!hasProfile) {
        const unauthFeatureBtn = doc.querySelector(
          'button[aria-label*="登录后使用"], button[aria-label*="Log in to use"], button[aria-label*="Sign in to use"], dialog#mobile-auth-dialog, #mobile-new-chat-description'
        );
        if (unauthFeatureBtn) {
          const al = String(unauthFeatureBtn.getAttribute?.("aria-label") || "").trim();
          return { loggedIn: false, reason: al ? `功能按钮提示「${al}」（未登录）` : "检测到未登录游客界面（mobile-auth-dialog）" };
        }
      }

      // 检测弹出登录对话框（即便页面背后存在游客输入框，弹窗要求登录也明确判定为未登录）
      if (doc.querySelectorAll) {
        const dialogs = Array.from(doc.querySelectorAll('[role="dialog"], [aria-modal="true"]'));
        for (const dlg of dialogs) {
          if (!isElementVisible(dlg)) continue;
          const dtxt = String(dlg.innerText || dlg.textContent || "").trim();
          if (/登录或注册|请先登录|登录以(?:继续|创建|生成|上传)|登录后(?:即可|才能|使用)|Log in or sign up|Sign up or log in|Log in to (?:continue|create|generate|upload)|Sign in to ChatGPT/i.test(dtxt)) {
            return { loggedIn: false, reason: "ChatGPT 弹出要求登录弹窗（未登录）" };
          }
        }

        // 检测顶部栏 / 导航栏 / 侧边栏中的「登录」「免费注册」「Log in」「Sign up for free」按钮（现代 ChatGPT 未登录时也会展示游客输入框，不能再用 !hasComposer 漏判！）
        const btns = Array.from(doc.querySelectorAll("button, a"));
        let loginCtaText = "";
        let signupCtaText = "";
        for (const el of btns) {
          if (!isElementVisible(el)) continue;
          const t = String(el.innerText || el.textContent || "").trim();
          if (!t || t.length > 28) continue;
          const inHeaderOrNav = !!(el.closest && el.closest('header, nav, aside, [role="dialog"], [aria-modal="true"]'));
          let nearTop = false;
          try {
            const r = typeof el.getBoundingClientRect === "function" ? el.getBoundingClientRect() : null;
            if (r && r.width > 0 && r.height > 0 && r.top <= 120) nearTop = true;
          } catch (_) {}
          if (/^(?:登录|登入|Log in|Sign in|Iniciar sesi[oó]n|ログイン)$/i.test(t) && (inHeaderOrNav || nearTop || !hasProfile)) {
            loginCtaText = loginCtaText || t;
          } else if (/^(?:免费注册|注册|Sign up|Sign up for free|Registrarse(?:\s+gratis)?|無料でサインアップ)$/i.test(t) && (inHeaderOrNav || nearTop || !hasProfile)) {
            signupCtaText = signupCtaText || t;
          }
        }
        if (loginCtaText && signupCtaText && !hasProfile) {
          return { loggedIn: false, reason: `页面顶部显示「${loginCtaText} / ${signupCtaText}」（未登录）` };
        }
        const hasComposer = !!doc.querySelector(COMPOSER_SEL);
        if ((loginCtaText || signupCtaText) && !hasComposer && !hasProfile) {
          return { loggedIn: false, reason: `页面显示「${loginCtaText || signupCtaText}」（未登录）` };
        }
        if (loginCtaText && !hasProfile && doc.querySelector && doc.querySelector("header")) {
          // 顶部 header 中出现独立「登录」按钮且无个人资料头像
          const hdrBtns = Array.from(doc.querySelector("header").querySelectorAll("button, a"));
          if (hdrBtns.some((b) => isElementVisible(b) && /^(?:登录|登入|Log in|Sign in|Iniciar sesi[oó]n|ログイン)$/i.test(String(b.innerText || b.textContent || "").trim()))) {
            return { loggedIn: false, reason: `页头显示「${loginCtaText}」按钮（未登录）` };
          }
        }
        const bodyTxt = _bodyText(doc);
        if (!hasProfile && /获取为你量身定制的回复|登录后即可获取基于已保存聊天的回答|还能创建图像、上传文件|Log in to get responses tailored to you/i.test(bodyTxt)) {
          return { loggedIn: false, reason: "侧边栏提示「登录后即可创建图像、上传文件」（未登录）" };
        }
        if (!hasComposer && !hasProfile && /log in or sign up|请先登录|登录或注册/i.test(bodyTxt)) {
          return { loggedIn: false, reason: "页面提示「请先登录 / Log in or sign up」" };
        }
        if (hasProfile || hasComposer) {
          return { loggedIn: true, reason: "" };
        }
      }
    } catch (_) {}
    return { loggedIn: null, reason: "" };
  }

  function isLoggedOut(doc) {
    return detectChatGptLoginState(doc).loggedIn === false;
  }

  function findDisabledSendButton(doc) {
    if (!doc || !doc.querySelectorAll) return null;
    const isBtnDisabled = (b) => !!(
      b && (
        b.disabled
        || b.getAttribute?.("aria-disabled") === "true"
        || b.hasAttribute?.("data-disabled")
        || b.getAttribute?.("data-disabled") === "true"
      )
    );
    const seen = new Set();
    const candidates = [];
    for (const sel of SEND_BTN_SELS) {
      try {
        for (const b of Array.from(doc.querySelectorAll(sel))) {
          if (seen.has(b)) continue;
          seen.add(b);
          if (isBtnDisabled(b)) candidates.push(b);
        }
      } catch (_) {}
    }
    // 兜底匹配包含 ChatGPT 新版发送箭头 SVG (`svg.icon-primary-action`) 的禁用按钮
    try {
      for (const svg of Array.from(doc.querySelectorAll('svg.icon-primary-action, svg[class*="icon-primary-action"]'))) {
        const b = svg.closest ? svg.closest("button") : svg.parentElement;
        if (b && !seen.has(b)) {
          seen.add(b);
          if (isBtnDisabled(b)) candidates.push(b);
        }
      }
    } catch (_) {}
    if (!candidates.length) return null;
    candidates.sort((a, b) => (isElementVisible(b) ? 4 : 0) + (b.closest?.("form") ? 2 : 0) - ((isElementVisible(a) ? 4 : 0) + (a.closest?.("form") ? 2 : 0)));
    return candidates[0];
  }

  function readSendButtonTooltipText(doc, btn) {
    const parts = [];
    const pushTxt = (v) => {
      const s = String(v || "").replace(/\s+/g, " ").trim();
      if (s && !parts.includes(s)) parts.push(s);
    };
    if (btn) {
      try {
        pushTxt(btn.getAttribute?.("title"));
        pushTxt(btn.getAttribute?.("aria-label"));
        pushTxt(btn.getAttribute?.("data-tooltip"));
        const descId = btn.getAttribute?.("aria-describedby");
        if (descId && doc && doc.getElementById) {
          const el = doc.getElementById(descId);
          if (el) pushTxt(el.innerText || el.textContent);
        }
        const p1 = btn.parentElement;
        if (p1) {
          pushTxt(p1.getAttribute?.("title"));
          pushTxt(p1.getAttribute?.("aria-label"));
          const pDesc = p1.getAttribute?.("aria-describedby");
          if (pDesc && doc && doc.getElementById) {
            const pel = doc.getElementById(pDesc);
            if (pel) pushTxt(pel.innerText || pel.textContent);
          }
        }
      } catch (_) {}
    }
    if (doc && doc.querySelectorAll) {
      try {
        for (const tip of Array.from(doc.querySelectorAll(TOOLTIP_OVERLAY_SEL))) {
          if (isElementVisible(tip)) {
            pushTxt(tip.innerText || tip.textContent);
          }
        }
      } catch (_) {}
    }
    return parts.join(" | ");
  }

  function _clipQuotaSnippet(text, maxLen = 140) {
    const s = String(text || "").replace(/\s+/g, " ").trim();
    if (!s) return "";
    return s.length > maxLen ? `${s.slice(0, maxLen)}…` : s;
  }

  function detectQuotaExceededWithMatch(text) {
    const raw = String(text || "");
    if (!raw.trim()) return null;
    const zeroInfo = extractZeroImageQuotaInfo(raw);
    if (zeroInfo) {
      return {
        message: zeroInfo.message,
        rule: "zero_image_quota",
        snippet: _clipQuotaSnippet(zeroInfo.snippet),
      };
    }
    const lines = raw.split(/[\r\n]+/).map((s) => s.trim()).filter(Boolean);
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const lineWindow = [lines[i - 1] || "", line, lines[i + 1] || ""].join(" ");
      const clauses = line
        .split(/(?:[。！？!?；;]|\.(?:\s|$))+/)
        .map((s) => s.trim())
        .filter(Boolean);
      for (const clause of clauses) {
        if (MODEL_FALLBACK_NOTICE_RE.test(lineWindow) && !EXPLICIT_IMAGE_OR_UPLOAD_QUOTA_RE.test(clause)) {
          continue;
        }
        if (NON_IMAGE_MODEL_LIMIT_RE.test(clause) && !EXPLICIT_IMAGE_OR_UPLOAD_QUOTA_RE.test(clause)) {
          continue;
        }
        // 先排除内容安全/防护限制类拒画（例如「生成的图片可能违反了关于青少年与儿童形象适当描绘的防护限制」），
        // 绝不可将「图片 + 防护限制」误判为账号额度耗尽！
        if (POLICY_GUARDRAIL_RE.test(clause) && !EXPLICIT_QUOTA_SIGNAL_RE.test(clause)) {
          continue;
        }
        if (POSITIVE_REMAINING_IMAGE_RE.test(clause)) {
          continue;
        }
        if (UPSELL_BENEFIT_RE.test(clause) && !HARD_EXHAUSTED_VERB_RE.test(clause)) {
          continue;
        }
        if (QUOTA_RESET_RE.test(clause) && (QUOTA_RESET_CONTEXT_RE.test(clause) || QUOTA_RESET_CONTEXT_RE.test(line))) {
          return {
            message: "触发 ChatGPT 生成配额重置限制",
            rule: "quota_reset",
            snippet: _clipQuotaSnippet(clause),
          };
        }
        if (EXPLICIT_ZH_QUOTA_RE.test(clause)) {
          return {
            message: "触发 ChatGPT 生成配额上限",
            rule: "explicit_zh_quota",
            snippet: _clipQuotaSnippet(clause),
          };
        }
        if (QUOTA_IMAGE_WORD_RE.test(clause) && IMAGE_QUOTA_EXHAUSTED_RE.test(clause)) {
          return {
            message: "触发 ChatGPT 图像生成配额上限",
            rule: "explicit_image_quota",
            snippet: _clipQuotaSnippet(clause),
          };
        }
        if (EXPLICIT_EN_QUOTA_RE.test(clause)) {
          return {
            message: "触发 ChatGPT 请求频率或额度限制",
            rule: "explicit_en_quota",
            snippet: _clipQuotaSnippet(clause),
          };
        }
      }
    }
    return null;
  }

  function detectQuotaExceeded(text) {
    const m = detectQuotaExceededWithMatch(text);
    return m ? m.message : "";
  }

  function matchQuotaAcrossSources({ explicitAlertText = "", assistantReplyText = "", pageAlertText = "", tooltipText = "", nowDate = null } = {}) {
    const baseDate = nowDate instanceof Date ? nowDate : (nowDate != null ? new Date(nowDate) : new Date());
    const nowSec = Math.round(baseDate.getTime() / 1000);
    const checkOne = (txt, source) => {
      const raw = String(txt || "");
      if (!raw.trim()) return null;
      const zeroInfo = extractZeroImageQuotaInfo(raw, baseDate);
      if (zeroInfo) {
        return {
          reason: "quota_exceeded",
          source,
          rule: "zero_image_quota",
          message: zeroInfo.message,
          snippet: _clipQuotaSnippet(zeroInfo.snippet),
          resetTime: zeroInfo.resetTime || "",
          cooldownHours: zeroInfo.cooldownHours ?? DEFAULT_QUOTA_COOLDOWN_HOURS,
          cooldownUntilTs: zeroInfo.cooldownUntilTs ?? (nowSec + Math.round(DEFAULT_QUOTA_COOLDOWN_HOURS * 3600)),
        };
      }
      const upInfo = extractUploadQuotaLimitInfo(raw, baseDate);
      if (upInfo) {
        return {
          reason: "upload_quota_exceeded",
          source,
          rule: "upload_quota",
          message: upInfo.message,
          snippet: _clipQuotaSnippet(upInfo.snippet),
          resetTime: upInfo.resetTime || "",
          cooldownHours: upInfo.cooldownHours ?? DEFAULT_QUOTA_COOLDOWN_HOURS,
          cooldownUntilTs: upInfo.cooldownUntilTs ?? (nowSec + Math.round(DEFAULT_QUOTA_COOLDOWN_HOURS * 3600)),
        };
      }
      const q = detectQuotaExceededWithMatch(raw);
      if (q) {
        const parsedReset = extractQuotaResetInfo(q.snippet || "", baseDate) || extractQuotaResetInfo(raw, baseDate);
        const resetTime = parsedReset ? parsedReset.resetTime : "";
        const cooldownHours = parsedReset ? parsedReset.cooldownHours : DEFAULT_QUOTA_COOLDOWN_HOURS;
        const cooldownUntilTs = parsedReset ? parsedReset.cooldownUntilTs : (nowSec + Math.round(DEFAULT_QUOTA_COOLDOWN_HOURS * 3600));
        const timeHint = resetTime ? `冷却至 ${resetTime}` : "未给出重置时间，按当前起冷却 24 小时";
        const feedbackMsg = q.snippet
          ? `${q.message}：「${_clipQuotaSnippet(q.snippet, 100)}」（${timeHint}）`
          : `${q.message}（${timeHint}）`;
        return {
          reason: "quota_exceeded",
          source,
          rule: q.rule,
          message: feedbackMsg,
          snippet: q.snippet,
          resetTime,
          cooldownHours,
          cooldownUntilTs,
        };
      }
      return null;
    };
    return (
      checkOne(explicitAlertText, "explicit_alert") ||
      checkOne(assistantReplyText, "assistant_reply") ||
      checkOne(tooltipText, "tooltip") ||
      checkOne(pageAlertText, "page_alert") ||
      null
    );
  }

  function detectUploadQuotaExceeded(text) {
    const info = extractUploadQuotaLimitInfo(text);
    return info ? info.message : "";
  }

  function detectUploadLimit(text) {
    const raw = String(text || "");
    if (!raw.trim()) return "";
    const low = raw.toLowerCase();
    for (const kw of UPLOAD_FAIL_WORDS) {
      if (low.includes(kw.toLowerCase())) return `参考图上传受限或失败 (${kw})`;
    }
    return "";
  }

  function detectContentRefusal(text) {
    const raw = String(text || "");
    if (!raw.trim()) return "";
    const low = raw.toLowerCase();
    for (const kw of REFUSE_KEYWORDS) {
      if (low.includes(kw.toLowerCase())) {
        return `ChatGPT 内容防护跳过 (${kw})`;
      }
    }
    return "";
  }

  function isSkipOnlyTaskReason(reason, errorText = "") {
    const code = String(reason || "").trim().toLowerCase();
    if (SKIP_ONLY_TASK_REASONS.has(code)) return true;
    const txt = String(errorText || "");
    if (!txt) return false;
    if (EXPLICIT_QUOTA_SIGNAL_RE.test(txt) || detectUploadQuotaExceeded(txt)) return false;
    if (HUMAN_CHECK_RE.test(txt) || /登录已失效|请先登录|未登录|log in or sign up/i.test(txt)) return false;
    return !!detectContentRefusal(txt) || detectMessageTooLong(txt);
  }

  function isHardAccountAnomaly(reason, errorText = "") {
    const code = String(reason || "").trim().toLowerCase();
    if (HARD_ACCOUNT_ANOMALY_REASONS.has(code)) return true;
    if (SKIP_ONLY_TASK_REASONS.has(code)) return false;
    const txt = String(errorText || "");
    if (!txt) return false;
    if (detectQuotaExceeded(txt) || detectUploadQuotaExceeded(txt)) return true;
    if (HUMAN_CHECK_RE.test(txt) || /登录已失效|请先登录|未登录|log in or sign up/i.test(txt)) return true;
    return false;
  }

  function evaluateBatchFailureAction({
    reason = "",
    errorText = "",
    hardStop = false,
    consecutiveFails = 0,
    maxConsecutiveFails = 3,
  } = {}) {
    const code = String(reason || "task_failed").trim().toLowerCase() || "task_failed";
    if (code === "stopped") {
      return {
        action: "stop",
        hardStop: false,
        skipOnly: false,
        countTowardFail: false,
        anomalyReason: "",
        consecutiveFails: Number(consecutiveFails || 0),
      };
    }
    const hard = !!hardStop || isHardAccountAnomaly(code, errorText);
    if (hard) {
      return {
        action: "halt_browser",
        hardStop: true,
        skipOnly: false,
        countTowardFail: false,
        anomalyReason: code,
        consecutiveFails: Number(consecutiveFails || 0),
      };
    }
    // 内容安全/青少年防护限制/提示词过长等单任务合规拒画：直接跳过当前任务、开新对话继续生成，不计入连败，绝不终止浏览器！
    if (isSkipOnlyTaskReason(code, errorText)) {
      return {
        action: "skip_next",
        hardStop: false,
        skipOnly: true,
        countTowardFail: false,
        anomalyReason: "",
        consecutiveFails: Number(consecutiveFails || 0),
      };
    }
    const nextConsec = Math.max(1, Number(consecutiveFails || 0) + 1);
    const cap = Math.max(1, Number(maxConsecutiveFails || 3));
    if (nextConsec >= cap) {
      return {
        action: "halt_browser",
        hardStop: true,
        skipOnly: false,
        countTowardFail: true,
        anomalyReason: "consecutive_failures",
        consecutiveFails: nextConsec,
      };
    }
    return {
      action: "continue_next",
      hardStop: false,
      skipOnly: false,
      countTowardFail: true,
      anomalyReason: "",
      consecutiveFails: nextConsec,
    };
  }

  function detectMessageTooLong(text) {
    const raw = String(text || "");
    if (!raw) return false;
    return TOO_LONG_RE.test(raw.slice(-2000));
  }

  function isElementVisible(el) {
    if (!el) return false;
    try {
      if (el.hidden) return false;
      if (typeof el.closest === "function" && el.closest("[hidden]")) return false;
      if (el.style) {
        if (el.style.display === "none" || el.style.visibility === "hidden" || el.style.opacity === "0") {
          return false;
        }
      }
      const st = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
      if (st && (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") === 0)) {
        return false;
      }
      if (typeof el.getBoundingClientRect === "function") {
        const r = el.getBoundingClientRect();
        if (r && r.width === 0 && r.height === 0 && el.tagName !== "INPUT") return false;
      }
    } catch (_) {}
    return true;
  }

  function isMainChatLoadingNode(el) {
    if (!el || !isElementVisible(el)) return false;
    try {
      if (typeof el.closest === "function" && el.closest(NON_GEN_LOADING_SCOPE_SEL)) {
        return false;
      }
    } catch (_) {}
    return true;
  }

  function isMainChatStopButton(el) {
    if (!el || !isElementVisible(el)) return false;
    if (el.disabled || el.getAttribute?.("aria-disabled") === "true") return false;
    try {
      if (typeof el.closest === "function" && el.closest(NON_GEN_STOP_SCOPE_SEL)) {
        return false;
      }
    } catch (_) {}
    return true;
  }

  function findVisibleComposer(doc) {
    if (!doc) return null;
    try {
      if (typeof doc.querySelectorAll === "function") {
        const els = Array.from(doc.querySelectorAll(COMPOSER_SEL) || []);
        if (els.length) {
          const activeVis = els.find((el) => {
            if (!el || !isElementVisible(el)) return false;
            const dis = !!el.disabled || el.getAttribute?.("aria-disabled") === "true" || el.getAttribute?.("contenteditable") === "false";
            return !dis;
          });
          if (activeVis) return activeVis;
          const anyVis = els.find((el) => el && isElementVisible(el));
          if (anyVis) return anyVis;
          return els[0] || null;
        }
      }
    } catch (_) {}
    try {
      return typeof doc.querySelector === "function" ? doc.querySelector(COMPOSER_SEL) : null;
    } catch (_) {
      return null;
    }
  }

  function rankFileInputs(doc) {
    if (!doc || !doc.querySelectorAll) return [];
    const inputs = Array.from(doc.querySelectorAll('input[type="file"]'));
    const composer = findVisibleComposer(doc);
    let composerForm = null;
    try {
      composerForm = (composer && typeof composer.closest === "function" ? composer.closest("form") : null)
        || (typeof doc.querySelectorAll === "function"
          ? Array.from(doc.querySelectorAll("form") || []).find((f) => f && isElementVisible(f))
          : null)
        || (doc.querySelector ? doc.querySelector("form") : null);
    } catch (_) {}

    const scored = [];
    for (let idx = 0; idx < inputs.length; idx++) {
      const el = inputs[idx];
      if (!el || el.disabled) continue;
      if (el.isConnected === false) continue;
      if (typeof el.hasAttribute === "function" && el.hasAttribute("capture")) continue;
      let score = 0;
      let inComposerForm = false;
      let elForm = null;
      try {
        elForm = typeof el.closest === "function" ? el.closest("form") : null;
        if (composerForm) {
          if (typeof composerForm.contains === "function" && composerForm.contains(el)) inComposerForm = true;
          else if (elForm && elForm === composerForm) inComposerForm = true;
        }
      } catch (_) {}
      if (inComposerForm) score += 20;
      // 严厉降权位于隐藏/旧 SPA 路由 <form> 内的失效 file input
      if (elForm && !isElementVisible(elForm)) score -= 50;
      try {
        if (typeof el.closest === "function") {
          if (el.closest("[hidden]")) score -= 40;
          const mainEl = el.closest('main, [role="main"]');
          if (mainEl) score += isElementVisible(mainEl) ? 8 : -30;
          if (el.closest('nav, aside, header, [role="dialog"]')) score -= 20;
        }
      } catch (_) {}
      if (el.multiple) score += 4;
      const acc = String(el.accept || "").trim().toLowerCase();
      if (!acc) score += 1.5;
      else if (acc.includes("image") || acc.includes("*")) score += 1;
      else score -= 10;
      scored.push({ el, score, idx, inComposerForm, accept: acc, multiple: !!el.multiple });
    }
    scored.sort((a, b) => (b.score - a.score) || (a.idx - b.idx));
    return scored.map((item) => item.el);
  }

  function pickBestFileInput(doc) {
    const ranked = rankFileInputs(doc);
    return ranked.length ? ranked[0] : null;
  }

  function dedupeUploadPaths(paths) {
    const out = [];
    const seen = new Set();
    for (const raw of Array.isArray(paths) ? paths : []) {
      const p = String(raw || "").trim();
      if (!p) continue;
      const key = p.replace(/\\/g, "/").toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(p);
    }
    return out;
  }

  function snapshotComposerAttachments(doc) {
    const empty = {
      previewImgs: 0,
      bgThumbs: 0,
      removeBtns: 0,
      chips: 0,
      skeletonTiles: 0,
      formHeight: 0,
      sendBtnReady: false,
    };
    if (!doc || !doc.querySelectorAll) return empty;

    const composer = findVisibleComposer(doc);
    let composerForm = null;
    try {
      composerForm = (composer && typeof composer.closest === "function" ? composer.closest("form") : null)
        || (typeof doc.querySelectorAll === "function"
          ? Array.from(doc.querySelectorAll("form") || []).find((f) => f && isElementVisible(f))
          : null)
        || (doc.querySelector ? doc.querySelector("form") : null);
    } catch (_) {}

    const roots = [];
    if (composerForm) roots.push(composerForm);
    try {
      for (const node of Array.from(doc.querySelectorAll('[data-composer-attachments], [data-testid*="attachment"]'))) {
        if (node && !roots.includes(node)) roots.push(node);
      }
    } catch (_) {}

    const previewImgSet = new Set();
    const bgThumbSet = new Set();
    const removeBtnSet = new Set();
    const chipSet = new Set();
    const skeletonTileSet = new Set();

    const ATT_URL_RE = /^(blob:|data:image\/)|oaiusercontent|estuary\/content|backend-api\/files|file-service|blob\.core\.windows\.net/i;
    const ATT_ALT_RE = /上传|附件|预览|uploaded|attachment|preview|thumbnail|image/i;
    const AVATAR_RE = /avatar|profile|头像|logo|icon|brand/i;
    const REMOVE_RE = /remove|delete|移除|删除|取消附件|移除文件|移除图片|删除文件|remove\s*(?:file|image|attachment)/i;
    const REMOVE_EXCLUDE_RE = /voice|语音|dictat|听写|stop|停止|clear\s*prompt|清空|think|思考|reason|推理|search|搜索|canvas|画布|deep\s*research|深度研究|create\s*image|创建图像|study|学习/i;
    const ADD_ATTACHMENT_BTN_RE = /^(?:add|attach|upload|plus|添加|上传|附带)|(?:add|attach|upload|plus)[-_ ]?(?:file|photo|image|attachment|context|btn)|(?:composer|file)[-_ ]?(?:plus|add|attach|upload)/i;

    try {
      for (const el of Array.from(doc.querySelectorAll('[data-composer-attachments] > *, [data-testid*="attachment"], [data-testid*="file-tile"], [data-testid*="upload-tile"]'))) {
        if (!el) continue;
        const tag = String(el.tagName || "").toUpperCase();
        if (tag === "INPUT" || tag === "FORM") continue;
        if (!isElementVisible(el)) continue;
        // 排除侧边栏/顶栏/历史对话气泡内带 attachment 字样的元素
        try {
          if (typeof el.closest === "function" && el.closest(
            'nav, aside, header, [data-user-message-bubble], [data-message-author-role], article[data-turn], [data-turn]'
          )) {
            continue;
          }
        } catch (_) {}
        const tidAttr = String((typeof el.getAttribute === "function" && el.getAttribute("data-testid")) || "");
        const ariaAttr = String((typeof el.getAttribute === "function" && el.getAttribute("aria-label")) || "");
        // 排除「+ 添加附件」按钮或工具 pill 按钮
        if (tag === "BUTTON") {
          if (ADD_ATTACHMENT_BTN_RE.test(tidAttr) || ADD_ATTACHMENT_BTN_RE.test(ariaAttr)) continue;
          try {
            if (typeof el.closest === "function" && el.closest("[data-pill]")) continue;
          } catch (_) {}
        }
        // 排除 ChatGPT 首页残留的空壳容器（如空的 <div data-testid="composer-attachments"></div>）
        if (/attachment/i.test(tidAttr) && !/tile|chip|item|card|preview/i.test(tidAttr)) {
          try {
            const hasChildMedia = !!(el.querySelector && el.querySelector('img, button, [role="progressbar"], [style*="background"]'));
            const hasText = String(el.innerText || el.textContent || "").trim().length > 0;
            const r = typeof el.getBoundingClientRect === "function" ? el.getBoundingClientRect() : null;
            if (!hasChildMedia && !hasText && (!r || r.width < 20 || r.height < 20)) continue;
          } catch (_) {}
        }
        chipSet.add(el);
      }
    } catch (_) {}

    let composerRect = null;
    try {
      if (composer && typeof composer.getBoundingClientRect === "function") {
        composerRect = composer.getBoundingClientRect();
      }
    } catch (_) {}

    const scanContainer = (container, isExplicitAttachmentZone) => {
      if (!container || typeof container.querySelectorAll !== "function") return;
      try {
        for (const img of Array.from(container.querySelectorAll("img"))) {
          if (!img || !isElementVisible(img)) continue;
          const src = String(img.currentSrc || img.src || "").trim();
          const alt = String(img.alt || "").trim();
          const cls = String(img.className || "");
          if (isExplicitAttachmentZone) {
            previewImgSet.add(img);
            continue;
          }
          if (AVATAR_RE.test(alt) || AVATAR_RE.test(cls)) continue;
          let largeEnough = false;
          try {
            const w = Number(img.naturalWidth || img.width || 0);
            const h = Number(img.naturalHeight || img.height || 0);
            if (w >= 40 || h >= 40) largeEnough = true;
            else if (typeof img.getBoundingClientRect === "function") {
              const r = img.getBoundingClientRect();
              if (r && (r.width >= 40 || r.height >= 40)) largeEnough = true;
            }
          } catch (_) {}
          if (ATT_URL_RE.test(src) || ATT_ALT_RE.test(alt) || (largeEnough && src)) {
            previewImgSet.add(img);
          }
        }
      } catch (_) {}

      try {
        for (const el of Array.from(container.querySelectorAll('[style*="background"], [style*="blob:"], [style*="data:image"]'))) {
          if (!el || !isElementVisible(el)) continue;
          const bg = String((el.style && el.style.backgroundImage) || (typeof el.getAttribute === "function" ? el.getAttribute("style") : "") || "");
          if (ATT_URL_RE.test(bg)) {
            bgThumbSet.add(el);
          }
        }
      } catch (_) {}

      try {
        for (const btn of Array.from(container.querySelectorAll("button"))) {
          if (!btn || !isElementVisible(btn)) continue;
          try {
            if (typeof btn.closest === "function" && btn.closest("[data-pill]")) continue;
          } catch (_) {}
          const label = [
            typeof btn.getAttribute === "function" ? btn.getAttribute("aria-label") : "",
            typeof btn.getAttribute === "function" ? btn.getAttribute("title") : "",
            typeof btn.getAttribute === "function" ? btn.getAttribute("data-testid") : "",
          ].filter(Boolean).join(" ");
          if (label && REMOVE_RE.test(label) && !REMOVE_EXCLUDE_RE.test(label)) {
            removeBtnSet.add(btn);
          }
        }
      } catch (_) {}

      // 汇总已就绪的实图/背景缩略图矩形与容器，防止把已完成图片自身的遮罩层、背景底色或 bgThumb 误判为「上传中灰色骨架」！
      const concreteThumbNodes = new Set([...previewImgSet, ...bgThumbSet]);
      const concreteRects = [];
      const concreteCards = new Set();
      for (const node of concreteThumbNodes) {
        if (!node) continue;
        try {
          if (typeof node.getBoundingClientRect === "function") {
            const nr = node.getBoundingClientRect();
            if (nr && nr.width >= 32 && nr.height >= 32) concreteRects.push(nr);
          }
          let card = node.parentElement;
          for (let depth = 0; depth < 3 && card && card !== container; depth += 1) {
            const cr = typeof card.getBoundingClientRect === "function" ? card.getBoundingClientRect() : null;
            if (cr && cr.width >= 32 && cr.height >= 32 && cr.width <= 260 && cr.height <= 260) {
              concreteCards.add(card);
            }
            card = card.parentElement;
          }
        } catch (_) {}
      }

      const isCoveredByConcreteThumb = (el) => {
        if (!el) return false;
        if (concreteThumbNodes.has(el)) return true;
        try {
          const bg = String((el.style && el.style.backgroundImage) || (typeof el.getAttribute === "function" ? el.getAttribute("style") : "") || "");
          if (ATT_URL_RE.test(bg)) return true;
        } catch (_) {}
        for (const node of concreteThumbNodes) {
          try {
            if (typeof el.contains === "function" && el.contains(node)) return true;
          } catch (_) {}
        }
        try {
          let p = el.parentElement;
          for (let depth = 0; depth < 3 && p && p !== container; depth += 1) {
            if (concreteCards.has(p)) return true;
            p = p.parentElement;
          }
        } catch (_) {}
        try {
          if (concreteRects.length && typeof el.getBoundingClientRect === "function") {
            const er = el.getBoundingClientRect();
            const eArea = er && er.width > 0 && er.height > 0 ? er.width * er.height : 0;
            if (eArea > 0) {
              for (const nr of concreteRects) {
                const ix = Math.max(0, Math.min(er.right, nr.right) - Math.max(er.left, nr.left));
                const iy = Math.max(0, Math.min(er.bottom, nr.bottom) - Math.max(er.top, nr.top));
                if (ix * iy >= eArea * 0.45) return true;
              }
            }
          }
        } catch (_) {}
        return false;
      };

      // 捕捉 ChatGPT 新版上传中的灰色骨架占位方块（排除已被实图覆盖的常驻 animate-pulse 垫底背景）
      try {
        const hardSkelSels = '[role="progressbar"], [aria-busy="true"], [data-testid*="uploading"], [data-testid*="file-loading"]';
        for (const el of Array.from(container.querySelectorAll(hardSkelSels))) {
          if (!el) continue;
          if (composer && (el === composer || (typeof el.contains === "function" && el.contains(composer)))) continue;
          if (!isElementVisible(el)) continue;
          skeletonTileSet.add(el);
        }
        const softSkelSels = '[class*="animate-pulse"], [class*="animate-shimmer"], [class*="skeleton"]';
        for (const el of Array.from(container.querySelectorAll(softSkelSels))) {
          if (!el || skeletonTileSet.has(el)) continue;
          if (composer && (el === composer || (typeof el.contains === "function" && el.contains(composer)))) continue;
          if (!isElementVisible(el)) continue;
          if (isCoveredByConcreteThumb(el)) continue;
          skeletonTileSet.add(el);
        }
      } catch (_) {}

      // 几何兜底：若表单上方出现 44~240px 的无文本方形占位卡片（如纯灰圆角格），排除已就绪实图及其遮罩层后计入 skeletonTiles
      if (composerRect && composerRect.top > 0) {
        try {
          for (const el of Array.from(container.querySelectorAll("div, span"))) {
            if (!el || skeletonTileSet.has(el)) continue;
            if (!isElementVisible(el)) continue;
            if (isCoveredByConcreteThumb(el)) continue;
            if (typeof el.getBoundingClientRect !== "function") continue;
            const r = el.getBoundingClientRect();
            if (!r || r.width < 44 || r.height < 44 || r.width > 240 || r.height > 240) continue;
            const aspect = r.width / r.height;
            if (aspect < 0.55 || aspect > 1.85) continue;
            if (r.bottom > composerRect.top + 12) continue;
            if (composer && typeof el.contains === "function" && el.contains(composer)) continue;
            const txt = String(el.innerText || el.textContent || "").trim();
            if (txt.length > 0) continue;
            if (el.querySelector && el.querySelector("img, button, textarea, input")) continue;
            try {
              if (typeof el.getAttribute === "function") {
                if (el.getAttribute("aria-hidden") === "true" || el.getAttribute("role") === "presentation") continue;
              }
              const st = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
              if (st) {
                const noBg = !st.backgroundColor || st.backgroundColor === "rgba(0, 0, 0, 0)" || st.backgroundColor === "transparent";
                const noBorder = !st.borderTopWidth || parseFloat(st.borderTopWidth) <= 0 || st.borderTopStyle === "none";
                if (noBg && noBorder) continue;
              }
            } catch (_) {}
            // 仅计叶子级占位块，避免父子嵌套重复计数
            let parentCounted = false;
            let p = el.parentElement;
            while (p && p !== container) {
              if (skeletonTileSet.has(p)) { parentCounted = true; break; }
              p = p.parentElement;
            }
            if (!parentCounted) skeletonTileSet.add(el);
          }
        } catch (_) {}
      }
    };

    for (const r of roots) {
      const explicit = r !== composerForm;
      scanContainer(r, explicit);
    }

    let formHeight = 0;
    try {
      if (composerForm && typeof composerForm.getBoundingClientRect === "function") {
        formHeight = Math.round(composerForm.getBoundingClientRect().height || 0);
      }
    } catch (_) {}

    let sendBtnReady = false;
    try {
      const compText = composer
        ? String(composer.tagName === "TEXTAREA" || composer.tagName === "INPUT" ? (composer.value || "") : (composer.innerText || composer.textContent || "")).trim()
        : "";
      if (!compText) {
        const scope = composerForm || doc;
        const sb = scope.querySelector && scope.querySelector('[data-testid="send-button"]');
        if (sb && isElementVisible(sb) && !sb.disabled && sb.getAttribute?.("aria-disabled") !== "true") {
          sendBtnReady = true;
        }
      }
    } catch (_) {}

    return {
      previewImgs: previewImgSet.size,
      bgThumbs: bgThumbSet.size,
      removeBtns: removeBtnSet.size,
      chips: chipSet.size,
      skeletonTiles: skeletonTileSet.size,
      formHeight,
      sendBtnReady,
    };
  }

  function addedAttachmentCount(beforeSnap, afterSnap) {
    if (!beforeSnap || !afterSnap) return 0;
    return Math.max(
      0,
      (afterSnap.previewImgs || 0) - (beforeSnap.previewImgs || 0),
      (afterSnap.bgThumbs || 0) - (beforeSnap.bgThumbs || 0),
      (afterSnap.removeBtns || 0) - (beforeSnap.removeBtns || 0),
      (afterSnap.chips || 0) - (beforeSnap.chips || 0),
      (afterSnap.skeletonTiles || 0) - (beforeSnap.skeletonTiles || 0)
    );
  }

  function addedConcreteAttachmentCount(beforeSnap, afterSnap) {
    if (!beforeSnap || !afterSnap) return 0;
    return Math.max(
      0,
      (afterSnap.previewImgs || 0) - (beforeSnap.previewImgs || 0),
      (afterSnap.bgThumbs || 0) - (beforeSnap.bgThumbs || 0),
      (afterSnap.removeBtns || 0) - (beforeSnap.removeBtns || 0),
      (afterSnap.chips || 0) - (beforeSnap.chips || 0)
    );
  }

  function hasNewAttachment(beforeSnap, afterSnap) {
    return addedAttachmentCount(beforeSnap, afterSnap) > 0;
  }

  function detectUploadChannelAccepted(beforeState, curSnap, curNet, curSpinners, _inputConsumed = false) {
    const bNet = Number(beforeState && beforeState.netStarted) || 0;
    const cNet = Number(curNet && curNet.startedCount) || 0;
    if (cNet > bNet) {
      return { accepted: true, reason: "net_upload_started" };
    }
    if (hasNewAttachment(beforeState && beforeState.snap, curSnap)) {
      return { accepted: true, reason: "dom_attachment_added" };
    }
    const bSpin = Number(beforeState && beforeState.spinners) || 0;
    if ((Number(curSpinners) || 0) > bSpin) {
      return { accepted: true, reason: "uploading_spinner" };
    }
    const bH = Number(beforeState && beforeState.formHeight) || 0;
    const cH = Number(curSnap && curSnap.formHeight) || 0;
    if (bH > 0 && cH - bH >= 44) {
      return { accepted: true, reason: "form_height_expanded" };
    }
    if (!(beforeState && beforeState.sendBtnReady) && !!(curSnap && curSnap.sendBtnReady)) {
      return { accepted: true, reason: "send_btn_activated" };
    }
    // v1.9.12: 严禁仅凭 input.files 被清空 (input_consumed) 误判上传已接收！
    // ChatGPT 切换新对话后，失效/被拒的 <input type="file"> 的 onChange 也会执行 value=""，
    // 若误判为已接收会直接跳过 paste/drop/CDP 备用通道并导致 0 张附件干等 100 秒或无参考图裸发！
    return { accepted: false, reason: "" };
  }

  function countHardUploadingSpinners(doc) {
    if (!doc || !doc.querySelectorAll) return 0;
    const sels = [
      'form [role="progressbar"]',
      'form [aria-busy="true"]',
      'form svg.animate-spin',
      'form [class*="animate-spin"]',
      'form [data-testid*="uploading"]',
      'form [data-testid*="file-loading"]',
      '[data-composer-attachments] [role="progressbar"]',
      '[data-composer-attachments] [aria-busy="true"]',
      '[data-composer-attachments] [class*="animate-spin"]',
      '[data-composer-attachments] [data-testid*="uploading"]',
    ];
    const seen = new Set();
    let count = 0;
    for (const sel of sels) {
      try {
        for (const el of Array.from(doc.querySelectorAll(sel))) {
          if (!el || seen.has(el)) continue;
          seen.add(el);
          if (isElementVisible(el)) count += 1;
        }
      } catch (_) {}
    }
    return count;
  }

  function _isPulseInsideLoadedThumbCard(el) {
    if (!el) return false;
    try {
      const checkHasLoadedMedia = (node) => {
        if (!node || typeof node.querySelectorAll !== "function") return false;
        for (const im of Array.from(node.querySelectorAll("img"))) {
          const src = String(im.currentSrc || im.src || "").trim();
          if (src && im.complete !== false && (Number(im.naturalWidth || im.width || 0) >= 32 || src.startsWith("blob:") || src.startsWith("data:image/"))) {
            return true;
          }
        }
        return false;
      };
      if (checkHasLoadedMedia(el)) return true;
      let p = el.parentElement;
      for (let depth = 0; depth < 3 && p; depth += 1) {
        const pr = typeof p.getBoundingClientRect === "function" ? p.getBoundingClientRect() : null;
        if (pr && pr.width > 280 && pr.height > 280) break;
        if (checkHasLoadedMedia(p)) return true;
        p = p.parentElement;
      }
    } catch (_) {}
    return false;
  }

  function countUploadingSpinners(doc) {
    if (!doc || !doc.querySelectorAll) return 0;
    const hardCount = countHardUploadingSpinners(doc);
    const softSels = [
      'form [class*="animate-pulse"]',
      'form [class*="animate-shimmer"]',
      'form [class*="skeleton"]',
      '[data-composer-attachments] [class*="animate-pulse"]',
    ];
    const seen = new Set();
    let softCount = 0;
    for (const sel of softSels) {
      try {
        for (const el of Array.from(doc.querySelectorAll(sel))) {
          if (!el || seen.has(el)) continue;
          seen.add(el);
          if (!isElementVisible(el)) continue;
          if (_isPulseInsideLoadedThumbCard(el)) continue;
          softCount += 1;
        }
      } catch (_) {}
    }
    return hardCount + softCount;
  }

  function evaluateUploadSettleState({
    expectedCount = 1,
    beforeSnap = null,
    curSnap = null,
    beforeNetCompleted = 0,
    curNet = null,
    hardSpinners = 0,
    softSpinners = 0,
    beforeFormHeight = 0,
  } = {}) {
    const exp = Math.max(1, Number(expectedCount) || 1);
    const concreteAdded = addedConcreteAttachmentCount(beforeSnap, curSnap);
    const totalAdded = addedAttachmentCount(beforeSnap, curSnap);
    const skelDelta = Math.max(0, Number((curSnap && curSnap.skeletonTiles) || 0) - Number((beforeSnap && beforeSnap.skeletonTiles) || 0));
    const netInFlight = Number((curNet && curNet.inFlightCount) || 0);
    const netCompletedDelta = Math.max(0, Number((curNet && curNet.completedCount) || 0) - Number(beforeNetCompleted || 0));
    const hardSpin = Math.max(0, Number(hardSpinners) || 0);
    const softSpin = Math.max(0, Number(softSpinners) || 0);
    const sendBtnReady = !!(curSnap && curSnap.sendBtnReady);
    const heightExpanded = Number(beforeFormHeight || 0) > 0 && (Number((curSnap && curSnap.formHeight) || 0) - Number(beforeFormHeight || 0) >= 44);

    // 1) 硬阻断：仍有真实网络上传请求在途 或 仍有明确进度条/转圈图标 -> 必须继续等待！
    if (netInFlight > 0) {
      return { ready: false, immediate: false, stableWaitMs: 0, reason: "net_in_flight", concreteAdded, totalAdded, skelDelta, netInFlight, netCompletedDelta };
    }
    if (hardSpin > 0) {
      return { ready: false, immediate: false, stableWaitMs: 0, reason: "hard_spinner", concreteAdded, totalAdded, skelDelta, netInFlight, netCompletedDelta };
    }

    // 2) 全量实图已渲染就绪 (concreteAdded >= expectedCount) 且无在途上传/无转圈：
    //    - 若骨架/脉冲也为 0 或 ChatGPT 自己已点亮蓝色发送钮 (sendBtnReady=true) -> 立即放行，绝不白等 100s！
    //    - 否则仅需短稳 1.8s 确认无新变化即可放行（兜底残余装饰性动画节点）。
    if (concreteAdded >= exp) {
      if ((skelDelta === 0 && softSpin === 0) || sendBtnReady) {
        return {
          ready: true,
          immediate: true,
          stableWaitMs: 0,
          reason: (skelDelta === 0 && softSpin === 0) ? "all_concrete_clean" : "all_concrete_send_ready",
          concreteAdded,
          totalAdded,
          skelDelta,
          netInFlight,
          netCompletedDelta,
        };
      }
      return {
        ready: true,
        immediate: false,
        stableWaitMs: 1800,
        reason: "all_concrete_net_idle",
        concreteAdded,
        totalAdded,
        skelDelta,
        netInFlight,
        netCompletedDelta,
      };
    }

    // 3) 尚不足预期张数：若仍有骨架格或脉冲，说明还有图正在传，继续等待
    if (skelDelta > 0 || softSpin > 0) {
      return {
        ready: false,
        immediate: false,
        stableWaitMs: 0,
        reason: skelDelta > 0 ? "skeleton_tiles" : "soft_spinner",
        concreteAdded,
        totalAdded,
        skelDelta,
        netInFlight,
        netCompletedDelta,
      };
    }

    // 4) 无任何阻断且输入框内已有明确新增附件或表单高度显著展开 -> 稳定 2.5s 后放行
    //    严禁在 concreteAdded===0 且未展开表单高度时仅凭 netCompletedDelta>0 放行（防止 0/N 无参考图裸发！）
    if (concreteAdded > 0 || heightExpanded) {
      return {
        ready: true,
        immediate: false,
        stableWaitMs: 2500,
        reason: "partial_stable_settle",
        concreteAdded,
        totalAdded,
        skelDelta,
        netInFlight,
        netCompletedDelta,
      };
    }

    return {
      ready: false,
      immediate: false,
      stableWaitMs: 0,
      reason: "waiting_thumbs",
      concreteAdded,
      totalAdded,
      skelDelta,
      netInFlight,
      netCompletedDelta,
    };
  }

  const NON_ALERT_SKIP_SEL =
    'nav, aside, #flowcue-gpt-panel, #flowcue-gpt-fab, #prompt-textarea, [contenteditable="true"], textarea, ' +
    '[data-user-message-bubble], [data-message-author-role="user"], [data-turn="user"], article[data-turn="user"], [data-testid*="user-message"], ' +
    'details, [data-testid*="thought"], [data-testid*="reasoning"], [data-testid*="chain-of-thought"], ' +
    '[role="navigation"], [data-testid*="sidebar"], [data-testid*="history"], header, footer, ' +
    '[role="menu"], [role="menubar"], [role="listbox"], [role="option"], template, iframe, ' +
    'grammarly-desktop-integration, grammarly-popups, grammarly-extension, [data-grammarly-shadow-root], ' +
    '[aria-hidden="true"], .sr-only, .visually-hidden';
  const PAGE_ALERT_SKIP_SEL = `${NON_ALERT_SKIP_SEL}, ${ASSISTANT_TURN_SEL}`;
  const EXPLICIT_ALERT_BANNER_SEL =
    '[role="alert"], [data-sonner-toast], [data-testid*="toast"], [data-testid*="error"], .text-token-text-error';

  function getNonComposerAlertText(doc) {
    if (!doc || !doc.querySelectorAll) return "";
    try {
      const skip = new Set(doc.querySelectorAll(PAGE_ALERT_SKIP_SEL));
      const parts = [];
      const walk = (node) => {
        if (!node || skip.has(node)) return;
        if (node.nodeType === 3) {
          const s = String(node.nodeValue || "").trim();
          if (s) parts.push(s);
          return;
        }
        if (node.nodeType !== 1) return;
        const tag = String(node.tagName || "").toUpperCase();
        if (
          tag === "SCRIPT" ||
          tag === "STYLE" ||
          tag === "SVG" ||
          tag === "NOSCRIPT" ||
          tag === "TEMPLATE" ||
          tag === "IFRAME" ||
          tag === "OPTION" ||
          tag.startsWith("GRAMMARLY-") ||
          tag.startsWith("WXT-") ||
          tag.startsWith("PLASMO-")
        ) return;
        if (node.hidden === true) return;
        if (typeof node.getAttribute === "function") {
          if (node.getAttribute("aria-hidden") === "true") return;
          const hv = node.getAttribute("hidden");
          if (hv !== null && hv !== undefined) return;
        }
        const cls = typeof node.className === "string" ? node.className : String(node.getAttribute?.("class") || "");
        if (cls && /(?:^|\s)(?:sr-only|visually-hidden)(?:\s|$)/.test(cls)) return;
        if (node.style) {
          if (node.style.display === "none" || node.style.visibility === "hidden" || node.style.opacity === "0") {
            return;
          }
        }
        if (typeof getComputedStyle === "function") {
          try {
            const st = getComputedStyle(node);
            if (st && (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") === 0)) {
              return;
            }
          } catch (_) {}
        }
        for (const ch of Array.from(node.childNodes || [])) walk(ch);
      };
      if (doc.body) walk(doc.body);
      return parts.join("\n").slice(-3500);
    } catch (_) {
      return "";
    }
  }

  function getExplicitAlertBannerText(doc) {
    if (!doc || !doc.querySelectorAll) return "";
    try {
      const parts = [];
      for (const el of Array.from(doc.querySelectorAll(EXPLICIT_ALERT_BANNER_SEL))) {
        if (!el || !isElementVisible(el)) continue;
        if (el.closest && el.closest(NON_ALERT_SKIP_SEL)) continue;
        const txt = String(el.innerText || el.textContent || "").trim();
        if (txt && !parts.includes(txt)) parts.push(txt);
      }
      return parts.join("\n").slice(-2000);
    } catch (_) {
      return "";
    }
  }

  function _extractAssistantVisibleText(el) {
    if (!el) return "";
    try {
      if (el.childNodes && el.childNodes.length > 0 && typeof el.querySelectorAll === "function") {
        const skip = new Set(el.querySelectorAll(
          'details, [data-testid*="thought"], [data-testid*="reasoning"], [data-testid*="chain-of-thought"], ' +
          '[data-user-message-bubble], [data-message-author-role="user"]'
        ));
        if (skip.size > 0) {
          const parts = [];
          const walk = (node) => {
            if (!node || skip.has(node)) return;
            if (node.nodeType === 3) {
              const s = String(node.nodeValue || "").trim();
              if (s) parts.push(s);
              return;
            }
            if (node.nodeType !== 1) return;
            const tag = String(node.tagName || "").toUpperCase();
            if (tag === "SCRIPT" || tag === "STYLE" || tag === "SVG" || tag === "NOSCRIPT") return;
            for (const ch of Array.from(node.childNodes || [])) walk(ch);
          };
          walk(el);
          return parts.join("\n").trim();
        }
      }
    } catch (_) {}
    return String(el.innerText || el.textContent || "").trim();
  }

  function queryTopLevelNodes(doc, sel) {
    if (!doc || !doc.querySelectorAll) return [];
    let raw = [];
    try {
      raw = Array.from(doc.querySelectorAll(sel) || []);
    } catch (_) {
      return [];
    }
    if (raw.length <= 1) return raw;
    const nodeSet = new Set(raw);
    const out = [];
    const seen = new Set();
    for (const el of raw) {
      if (!el || seen.has(el)) continue;
      seen.add(el);
      let hasMatchedAncestor = false;
      try {
        let p = el.parentElement || el.parentNode;
        let guard = 0;
        while (p && guard < 40) {
          if (nodeSet.has(p)) {
            hasMatchedAncestor = true;
            break;
          }
          p = p.parentElement || p.parentNode;
          guard += 1;
        }
      } catch (_) {}
      if (!hasMatchedAncestor) out.push(el);
    }
    return out;
  }

  function extractImageIdentityKeys(rawSrc) {
    const s = String(rawSrc || "").trim();
    if (!s) return [];
    const keys = [s];
    try {
      const mId = /[?&]id=([A-Za-z0-9_-]{8,})/i.exec(s);
      if (mId) keys.push(`id:${mId[1].toLowerCase()}`);
      const mFile = /\b(file[-_][A-Za-z0-9]{8,})\b/i.exec(s);
      if (mFile) keys.push(`file:${mFile[1].toLowerCase()}`);
      if (/^https?:\/\//i.test(s)) {
        const u = new URL(s);
        const basePath = `${u.origin}${u.pathname}`.toLowerCase();
        // 仅当路径本身含长随机文件段（排除共用接口如 /backend-api/estuary/content）时作为稳定键
        if (u.pathname.length > 24 && !/\/(?:estuary\/content|files\/download|f\/download)\/?$/i.test(u.pathname)) {
          keys.push(`path:${basePath}`);
        }
      }
    } catch (_) {}
    return keys;
  }

  function _normalizePromptTextForMatch(raw) {
    return String(raw || "")
      .toLowerCase()
      .replace(/[\s\u3000]+/g, "")
      .replace(/[.,!?;:'"`~()\[\]{}<>《》【】（）「」『』，。！？；：、\-_=+*/\\|@#%^&]/g, "");
  }

  function doesUserBubbleMatchPrompt(bubbleEl, expectedPromptText) {
    const expNorm = _normalizePromptTextForMatch(expectedPromptText);
    if (expNorm.length < 16) return true;
    const rawBubble = String((bubbleEl && (bubbleEl.innerText || bubbleEl.textContent)) || "").trim();
    const bubNorm = _normalizePromptTextForMatch(rawBubble);
    if (bubNorm.length < 12) return true; // 兼容极简测试替身或纯图气泡
    if (bubNorm.includes(expNorm) || expNorm.includes(bubNorm)) return true;

    // 针对同项目共享前缀（如 RAW DSLR...）的长提示词，重点校验中段与尾段场景动作指纹！
    const sliceLen = Math.min(22, Math.max(12, Math.floor(expNorm.length / 4)));
    const midPos = Math.max(0, Math.floor((expNorm.length - sliceLen) * 0.5));
    const endPos = Math.max(0, Math.floor((expNorm.length - sliceLen) * 0.82));
    const anchors = [
      expNorm.slice(0, sliceLen),
      expNorm.slice(midPos, midPos + sliceLen),
      expNorm.slice(endPos, endPos + sliceLen),
    ];
    const startHit = bubNorm.includes(anchors[0]);
    const midHit = bubNorm.includes(anchors[1]);
    const endHit = bubNorm.includes(anchors[2]);
    // 中段或尾段命中任意一个（区分 A/B 不同场景的核心段），即确认归属正确
    if (midHit || endHit) return true;
    // 若仅开头风格前缀命中而中段与尾段完全不符，说明页面上是另一条任务的提示词！
    if (startHit && !midHit && !endHit && expNorm.length >= 48) return false;

    // 兜底：基于 4-gram 字符滑窗重叠度判断（容忍 ChatGPT UI 附加的“创建图像”标签或少量截断）
    const makeGrams = (s) => {
      const set = new Set();
      const tail = s.length > 60 ? s.slice(Math.floor(s.length * 0.25)) : s;
      for (let i = 0; i <= tail.length - 4; i += 2) {
        set.add(tail.slice(i, i + 4));
      }
      return set;
    };
    const gExp = makeGrams(expNorm);
    const gBub = makeGrams(bubNorm);
    if (!gExp.size || !gBub.size) return true;
    let hits = 0;
    for (const g of gExp) {
      if (gBub.has(g)) hits += 1;
    }
    return (hits / gExp.size) >= 0.35;
  }

  function _candidateGeneratedImgInfo(img, doc, minWidth = 128) {
    if (!img || !isElementVisible(img)) return { match: false, ready: false, src: "" };
    const inGallery = !!(img.closest && img.closest('[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"]'));
    const inAssistant = !!(img.closest && img.closest(ASSISTANT_TURN_SEL));
    try {
      // 严禁使用 [class*="user-message"] 子串选择器！ChatGPT (Tailwind v4) 外层滚动容器
      // group/thread-scroll-layout 带有含 user-message 子串的 has-[...] 工具类，会误杀全部成品图。
      if (img.closest && img.closest(
        'form, [data-composer-attachments], [data-user-message-bubble], [data-message-author-role="user"], ' +
        'article[data-turn="user"], [data-turn="user"], [data-testid*="user-message"], ' +
        'nav, aside, header, footer'
      )) {
        return { match: false, ready: false, src: "" };
      }
      if (!inGallery && img.closest && img.closest('[aria-label*="参考"], [aria-label*="reference"], [aria-label*="用户附件"]')) {
        return { match: false, ready: false, src: "" };
      }
    } catch (_) {}
    const alt = String(img.alt || img.getAttribute?.("alt") || "").trim();
    const cls = String(img.className || "");
    const hasGenAlt = /^已生成图|^生成.*图|^Generated image/i.test(alt);
    if (!inGallery && /^用户附件/.test(alt)) return { match: false, ready: false, src: "" };
    if (!inGallery && !hasGenAlt && (/avatar|profile|头像|logo|brand|emoji|icon/i.test(alt) || /avatar|profile|logo|emoji|icon/i.test(cls))) {
      return { match: false, ready: false, src: "" };
    }
    const src = String(img.currentSrc || img.src || img.getAttribute?.("src") || "").trim();
    if (!src) return { match: false, ready: false, src: "" };
    // 排除新对话首页「热门 / 模板 / 发现 / 建议按钮」图标与配图（例如首页输入框下方的建议词条小图标），防止被误判为残留生成图
    if (!inGallery && !inAssistant) {
      try {
        if (img.closest && img.closest(
          '[data-testid*="starter"], [data-testid*="template"], [data-testid*="explore"], ' +
          '[data-testid*="discover"], [data-testid*="inspiration"], [data-testid*="preset"], ' +
          '[data-testid*="suggestion"], [data-testid*="carousel"], button, [role="button"], [role="menuitem"], [role="option"]'
        )) {
          return { match: false, ready: false, src: "" };
        }
      } catch (_) {}
    }
    const nw = Number(img.naturalWidth || 0);
    const nh = Number(img.naturalHeight || 0);
    const dw = Number(img.width || 0);
    const dh = Number(img.height || 0);
    // 若真实渲染尺寸小于 64x64（例如 20x20 高分屏小图标/emoji），绝非生成成品图
    try {
      if (typeof img.getBoundingClientRect === "function") {
        const r = img.getBoundingClientRect();
        if (r && r.width > 0 && r.height > 0 && r.width < 64 && r.height < 64) {
          return { match: false, ready: false, src: "" };
        }
      }
    } catch (_) {}
    if (nw > 0 && nh > 0 && nw < 64 && nh < 64) {
      return { match: false, ready: false, src: "" };
    }
    // 位于助手气泡/画廊之外且无「已生成图」alt 时，排除静态 CDN 装饰图/图标（oaistatic/favicon/emoji）与未加载的 0x0 占位
    if (!inGallery && !inAssistant && !hasGenAlt) {
      if (/oaistatic\.com|favicon|emoji|\/icons?\//i.test(src)) {
        return { match: false, ready: false, src: "" };
      }
      if (nw === 0 && nh === 0 && dw === 0 && dh === 0) {
        return { match: false, ready: false, src: "" };
      }
    }
    const looksGenerated = (
      inGallery ||
      hasGenAlt ||
      src.startsWith("blob:") ||
      src.startsWith("data:image/") ||
      src.includes("estuary/content") ||
      src.includes("oaiusercontent.com") ||
      (src.includes("oaistatic.com") && (inAssistant || hasGenAlt)) ||
      src.includes("backend-api") ||
      src.includes("chatgpt.com") ||
      src.includes("openai.com") ||
      src.includes("blob.core.windows.net") ||
      (inAssistant && ((nw >= minWidth && nh >= minWidth) || dw >= minWidth || dh >= minWidth || img.complete === false || (nw === 0 && nh === 0)))
    );
    if (!looksGenerated) return { match: false, ready: false, src: "" };
    if (nw > 0 && nh > 0) {
      return { match: true, ready: nw >= minWidth && nh >= minWidth && img.complete !== false, src };
    }
    // Fake/headlessDOM fallback where naturalWidth may not be populated on complete=true
    if (img.complete && dw >= minWidth) {
      return { match: true, ready: true, src };
    }
    return { match: true, ready: false, src };
  }

  function isLikelyGeneratedImg(img, doc, minWidth = 128) {
    const info = _candidateGeneratedImgInfo(img, doc, minWidth);
    return !!(info.match && info.ready);
  }

  function collectPageGeneratedImageKeys(doc, minWidth = 64, opts = null) {
    const keys = new Set();
    if (!doc || !doc.querySelectorAll) return keys;
    const requireReadyOutsideTurn = !!(opts && opts.requireReadyOutsideTurn);
    const candidates = Array.from(doc.querySelectorAll(
      '[data-testid="generated-image-gallery"] img, [data-testid="generated-image-preview"] img, ' +
      'img[alt^="已生成图"], img[alt^="Generated image"], ' +
      '[data-conversation-role="assistant"] img, [data-message-author-role="assistant"] img, ' +
      'article[data-turn="assistant"] img, [data-turn="assistant"] img, ' +
      '[data-content-search-unit-key$=":assistant"] img, main img'
    ));
    for (const img of candidates) {
      if (!img || !isElementVisible(img)) continue;
      const info = _candidateGeneratedImgInfo(img, doc, minWidth);
      if (!info.match || !info.src) continue;
      if (requireReadyOutsideTurn && !info.ready) {
        const inTurnOrGallery = !!(img.closest && img.closest(
          `[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"], ${ASSISTANT_TURN_SEL}`
        ));
        if (!inTurnOrGallery) continue;
      }
      for (const k of extractImageIdentityKeys(info.src)) keys.add(k);
    }
    return keys;
  }

  function isCleanNewChatState(doc, curPath = "", prevPath = "") {
    if (!doc || !doc.querySelectorAll) {
      return { clean: false, userCount: 0, assistantCount: 0, genImgCount: 0, onOldConv: false };
    }
    // 仅统计当前可见的对话气泡（忽略 SPA 切换后被 display:none/hidden 缓存的旧路由残影）
    const userCount = queryTopLevelNodes(doc, USER_TURN_SEL).filter((el) => isElementVisible(el)).length;
    const assistantCount = queryTopLevelNodes(doc, ASSISTANT_TURN_SEL).filter((el) => isElementVisible(el)).length;
    const genKeys = collectPageGeneratedImageKeys(doc, 128, { requireReadyOutsideTurn: true });
    const pNow = String(curPath || "").trim();
    const pPrev = String(prevPath || "").trim();
    const onOldConv = Boolean(
      (pNow && /^\/c\//i.test(pNow)) && (!pPrev || pNow === pPrev || userCount > 0 || assistantCount > 0 || genKeys.size > 0)
    );
    const clean = userCount === 0 && assistantCount === 0 && genKeys.size === 0 && !onOldConv;
    return { clean, userCount, assistantCount, genImgCount: genKeys.size, onOldConv };
  }

  function inspectTurnState(doc, baselineUserCount = 0, minWidth = 128, imageAnchorUserCount = null, opts = null) {
    const options = opts && typeof opts === "object" ? opts : {};
    const excludeImgKeys = options.excludeImgKeys instanceof Set ? options.excludeImgKeys : null;
    const expectedPromptText = String(options.expectedPromptText || "").trim();

    if (!doc || !doc.querySelectorAll) {
      return {
        userCount: 0,
        assistantsCount: 0,
        loading: false,
        stopVisible: false,
        hasPendingImg: false,
        generatingText: false,
        imageCreatedText: false,
        hasImageCard: false,
        hasActionBar: false,
        hasOwnUserBubble: false,
        promptMismatch: false,
        images: [],
        replyText: "",
      };
    }
    const userBubbles = queryTopLevelNodes(doc, USER_TURN_SEL);
    const userCount = userBubbles.length;
    const lastUser = userCount > 0 ? userBubbles[userCount - 1] : null;
    const imgAnchorIdx = imageAnchorUserCount == null ? baselineUserCount : Number(imageAnchorUserCount);
    // 防串图核心铁律：当前任务的用户气泡未落入 DOM（userCount <= imgAnchorIdx）前，严禁回退锚定到上一条任务的气泡！
    const hasOwnUserBubble = userCount > imgAnchorIdx && imgAnchorIdx >= 0;
    const imgAnchorUser = hasOwnUserBubble ? userBubbles[imgAnchorIdx] : null;

    const afterEl = (anchor, el) => {
      if (!anchor || !el) return true;
      if (typeof anchor.compareDocumentPosition !== "function") return true;
      const pos = anchor.compareDocumentPosition(el);
      return !!(pos & 4); // Node.DOCUMENT_POSITION_FOLLOWING
    };

    const assistants = queryTopLevelNodes(doc, ASSISTANT_TURN_SEL).filter(
      (el) => userCount > baselineUserCount && afterEl(lastUser, el)
    );

    let loading = false;
    const loadingNodes = Array.from(doc.querySelectorAll(LOADING_SEL));
    for (const lb of loadingNodes) {
      if ((userCount <= baselineUserCount || afterEl(lastUser, lb)) && isMainChatLoadingNode(lb)) {
        loading = true;
        break;
      }
    }

    let stopVisible = false;
    const stops = Array.from(doc.querySelectorAll(STOP_BTN_SEL));
    for (const s of stops) {
      if (isMainChatStopButton(s)) {
        stopVisible = true;
        break;
      }
    }

    let hasActionBar = false;
    const actionBtns = Array.from(doc.querySelectorAll(ACTION_BAR_SEL));
    for (const ab of actionBtns) {
      if (userCount > baselineUserCount && afterEl(lastUser, ab) && isElementVisible(ab)) {
        hasActionBar = true;
        break;
      }
    }

    // 校验当前锚定用户气泡的文本是否确实属于本任务（防止残留旧对话串图）
    const promptMismatch = Boolean(
      hasOwnUserBubble && expectedPromptText && !doesUserBubbleMatchPrompt(imgAnchorUser, expectedPromptText)
    );

    const seenSrc = new Set();
    const images = [];
    let hasPendingImg = false;
    let hasImageCard = false;
    if (hasOwnUserBubble && !promptMismatch) {
      const candidates = Array.from(doc.querySelectorAll(
        '[data-testid="generated-image-gallery"] img, [data-testid="generated-image-preview"] img, ' +
        'img[alt^="已生成图"], img[alt^="Generated image"], ' +
        '[data-conversation-role="assistant"] img, [data-message-author-role="assistant"] img, ' +
        'article[data-turn="assistant"] img, [data-turn="assistant"] img, ' +
        '[data-content-search-unit-key$=":assistant"] img, main img'
      ));
      for (const img of candidates) {
        if (!afterEl(imgAnchorUser, img)) continue;

        const info = _candidateGeneratedImgInfo(img, doc, minWidth);
        if (!info.match) continue;
        if (excludeImgKeys && excludeImgKeys.size > 0) {
          const imgKeys = extractImageIdentityKeys(info.src);
          if (imgKeys.some((k) => excludeImgKeys.has(k))) continue;
        }
        if (!info.ready) {
          hasPendingImg = true;
          continue;
        }
        if (!seenSrc.has(info.src)) {
          seenSrc.add(info.src);
          images.push(img);
        }
      }

      // ChatGPT 新版会将 generated-image-gallery / generated-image-preview 渲染在 ASSISTANT_TURN_SEL 同级/外侧容器内
      if (!hasImageCard) {
        try {
          const galNodes = Array.from(doc.querySelectorAll(
            '[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"]'
          ));
          for (const gn of galNodes) {
            if (
              gn &&
              afterEl(imgAnchorUser, gn) &&
              isElementVisible(gn) &&
              !(gn.closest && gn.closest(`${USER_TURN_SEL}, form, nav, aside, header, footer`))
            ) {
              hasImageCard = true;
              break;
            }
          }
        } catch (_) {}
      }

      // 检测是否已渲染生成图片卡片容器 / CSS background-image / 编辑图片按钮（防止慢网下图片未解码完时误判「仅回复文字」）
      for (const aNode of assistants) {
        if (!aNode || typeof aNode.querySelectorAll !== "function") continue;
        try {
          if (
            aNode.querySelector(
              '[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"], [data-testid*="image-gen"]'
            )
          ) {
            hasImageCard = true;
          }
        } catch (_) {}
        try {
          for (const btn of Array.from(aNode.querySelectorAll("button"))) {
            const bt = String(btn.getAttribute?.("aria-label") || btn.innerText || btn.textContent || "").trim();
            if (/^(?:编辑|Edit|Edit image|下载(?:此)?图|Download(?: this)? image)$/i.test(bt) && isElementVisible(btn)) {
              hasImageCard = true;
              break;
            }
          }
        } catch (_) {}
        if (!images.length) {
          try {
            const bgNodes = Array.from(aNode.querySelectorAll('[style*="background"], [style*="oaiusercontent"], [style*="estuary"]'));
            for (const el of bgNodes) {
              const bg = String((el.style && el.style.backgroundImage) || el.getAttribute?.("style") || "");
              const mUrl = /url\(["']?((?:https?:|blob:|data:image\/)[^"')]+)["']?\)/i.exec(bg);
              if (!mUrl) continue;
              const bgSrc = mUrl[1].trim();
              if (!/(?:oaiusercontent|estuary\/content|backend-api|chatgpt\.com|oaistatic|blob:|data:image\/)/i.test(bgSrc)) continue;
              if (excludeImgKeys && excludeImgKeys.size > 0) {
                const bgKeys = extractImageIdentityKeys(bgSrc);
                if (bgKeys.some((k) => excludeImgKeys.has(k))) continue;
              }
              const r = typeof el.getBoundingClientRect === "function" ? el.getBoundingClientRect() : null;
              const rw = Number((r && r.width) || 0);
              const rh = Number((r && r.height) || 0);
              hasImageCard = true;
              if ((rw >= minWidth && rh >= minWidth) && !seenSrc.has(bgSrc)) {
                seenSrc.add(bgSrc);
                images.push({
                  src: bgSrc,
                  currentSrc: bgSrc,
                  naturalWidth: Math.round(rw),
                  naturalHeight: Math.round(rh),
                  width: Math.round(rw),
                  height: Math.round(rh),
                  complete: true,
                  _fromBg: true,
                });
              }
            }
          } catch (_) {}
        }
      }
    }

    let replyText = "";
    for (let i = assistants.length - 1; i >= 0; i--) {
      const m = assistants[i];
      if (m.querySelector && m.querySelector(USER_TURN_SEL)) continue;
      const txt = _extractAssistantVisibleText(m);
      if (txt) {
        replyText = txt;
        break;
      }
    }
    const generatingText = !images.length && !!replyText && GENERATING_TEXT_RE.test(replyText);
    const imageCreatedText = !images.length && !!replyText && IMAGE_CREATED_TEXT_RE.test(replyText);

    return {
      userCount,
      assistantsCount: assistants.length,
      loading,
      stopVisible,
      hasPendingImg,
      generatingText,
      imageCreatedText,
      hasImageCard,
      hasActionBar,
      hasOwnUserBubble,
      promptMismatch,
      images,
      replyText,
    };
  }

  function evaluateRefusalDecision(turn, refusalText, { consecutiveHits = 0 } = {}) {
    const t = turn || {};
    const hasImages = Array.isArray(t.images) && t.images.length > 0;
    if (hasImages) {
      return { action: "ignore_has_images", refuseErr: "" };
    }
    const busy = !!(t.loading || t.stopVisible || t.hasPendingImg || t.generatingText);
    if (busy) {
      // 正在思考、流式输出或出图渲染期间绝不可提前按内容防护中止！
      return { action: "ignore_busy", refuseErr: "" };
    }
    const txt = String(refusalText || "").trim();
    if (!txt) return { action: "none", refuseErr: "" };
    const refuseErr = detectContentRefusal(txt);
    if (!refuseErr || detectQuotaExceeded(txt)) {
      return { action: "none", refuseErr: "" };
    }
    // 若已出现回复底部操作栏（复制/赞/踩/重试）说明回复彻底完结，立刻跳过；
    // 否则需连续 2 次非忙碌轮询确认，防止「思考结束 -> 启动生图画板」短暂空窗误杀！
    if (t.hasActionBar || Number(consecutiveHits || 0) >= 2) {
      return { action: "refuse", refuseErr };
    }
    return { action: "confirm_wait", refuseErr };
  }

  function evaluateQuotaDecision(turn, sources = {}, { consecutiveHits = 0 } = {}) {
    const t = turn || {};
    const hasImages = Array.isArray(t.images) && t.images.length > 0;
    const hasImageProgress = !!(hasImages || t.hasPendingImg || t.hasImageCard || t.imageCreatedText);
    const busy = !!(t.loading || t.stopVisible || t.hasPendingImg || t.generatingText);
    const hit = matchQuotaAcrossSources({
      explicitAlertText: sources.explicitAlertText || "",
      assistantReplyText: sources.replyText != null ? sources.replyText : (t.replyText || ""),
      pageAlertText: sources.pageAlertText || "",
    });
    if (!hit) {
      return { action: "none", hit: null };
    }
    if (hasImageProgress) {
      // 当前轮已出图或正在出图/渲染卡片时绝不中途误杀丢图；若账号确实耗尽，下一条发包前预检会干净拦截。
      return { action: "ignore_has_image", hit };
    }
    if (busy && hit.source !== "explicit_alert") {
      return { action: "ignore_busy", hit };
    }
    if (hit.source === "explicit_alert" || t.hasActionBar || Number(consecutiveHits || 0) >= 2) {
      return { action: "halt", hit };
    }
    return { action: "confirm_wait", hit };
  }

  function evaluateWaitDecision(turn, timing = {}) {
    const busy = !!(turn.loading || turn.stopVisible || turn.hasPendingImg || turn.generatingText);
    const hasImages = Array.isArray(turn.images) && turn.images.length > 0;
    const elapsedMs = Number(timing.elapsedSinceSendMs || 0);
    const minWaitMs = Number(timing.minWaitBeforeNoImageMs ?? 20000);
    const idleMs = Number(timing.idleMs || 0);
    const graceWithBarMs = Number(timing.idleGraceWithActionBarMs ?? DEFAULT_IMAGE_LOAD_GRACE_MS);
    const graceNoBarMs = Number(timing.idleGraceNoActionBarMs ?? Math.max(DEFAULT_IMAGE_LOAD_GRACE_MS, graceWithBarMs));
    const requiredGraceMs = turn.hasActionBar ? graceWithBarMs : graceNoBarMs;
    const hasCreatedSignal = !!(turn.imageCreatedText || turn.hasImageCard);

    if (hasImages) {
      if (!busy && Number(timing.stableHits || 0) >= 2) return "done";
      if (busy && Number(timing.busyImgStableMs || 0) >= Number(timing.busyImgSettleMs ?? 25000)) return "done";
      return "wait_images_settle";
    }
    if (busy || !turn.assistantsCount || (!String(turn.replyText || "").trim() && !hasCreatedSignal)) {
      return "wait_busy";
    }
    if (timing.textChanged) {
      return "wait_streaming";
    }
    // 页面已明确出现「图片生成成功 / 已生成...画面」或图片卡片容器：严禁当成「只回复文字」提前补发！
    // 加倍宽容等待慢网下载成品大图（至少 90 秒），若确实加载失败则走 image_load_timeout 而不浪费二次生图配额。
    if (hasCreatedSignal) {
      const imageFinalWaitMs = Math.max(requiredGraceMs * 2, 90000);
      if (elapsedMs >= minWaitMs && idleMs >= imageFinalWaitMs) {
        return "image_load_timeout";
      }
      return "wait_image_load";
    }
    if (elapsedMs >= minWaitMs && idleMs >= requiredGraceMs) {
      return "no_image";
    }
    return "wait_grace";
  }

  function isSendConfirmed({
    userCount = 0,
    usersBefore = 0,
    stopVisible = false,
    loading = false,
    composerEmpty = false,
    hasSubmitted = true,
    hadPromptBeforeSubmit = true,
  } = {}) {
    // 核心防误判铁律：在真正写入描述词并触发发送之前，绝对禁止把“原本就是空的输入框 + 侧边栏/瞬态加载节点”误判为已发送！
    if (hasSubmitted === false) return false;
    if (Number(userCount) > Number(usersBefore)) return true;
    if (stopVisible) return true;
    if (loading && composerEmpty && hadPromptBeforeSubmit !== false) return true;
    return false;
  }

  function shouldBailUnconfirmedSend(turn, {
    elapsedSinceSendMs = 0,
    composerHasUnsentContent = false,
    sendBtnVisible = false,
    minBailWaitMs = 25000,
  } = {}) {
    const t = turn || {};
    if (Number(elapsedSinceSendMs || 0) < Number(minBailWaitMs || 25000)) return false;
    if (t.hasOwnUserBubble) return false;
    if (Number(t.assistantsCount || 0) > 0) return false;
    if (t.loading || t.stopVisible || t.hasPendingImg || t.generatingText || t.hasImageCard) return false;
    if (Array.isArray(t.images) && t.images.length > 0) return false;
    return Boolean(composerHasUnsentContent || sendBtnVisible);
  }

  function shouldRetrySendError(err) {
    if (!err) return true;
    const anomaly = String(err.anomaly || "").trim().toLowerCase();
    if (
      anomaly === "human_check" ||
      anomaly === "logged_out" ||
      anomaly === "not_logged_in" ||
      anomaly === "quota_exceeded" ||
      anomaly === "upload_quota_exceeded" ||
      anomaly === "upload_limit" ||
      anomaly === "content_refusal" ||
      anomaly === "message_too_long" ||
      anomaly === "new_chat_failed" ||
      anomaly === "prompt_mismatch" ||
      anomaly === "stopped"
    ) {
      return false;
    }
    const msg = String(err.message || err || "");
    if (/人机验证|登录已失效|未登录|请先登录|消息过长|已停止|配额|0\s*张(?:图像|图片)|0\s*images?\s*(?:remaining|left)|limit|quota|Too many requests/i.test(msg)) {
      return false;
    }
    return true;
  }

  function isExtensionContextInvalidatedMsg(msg) {
    return /context invalidated|extension-context-invalidated|插件上下文(?:已)?失效/i.test(String(msg || ""));
  }

  function shouldFallbackToNativeWs(closeReason) {
    return /relay-timeout|relay-disconnected|relay-no-ack|Receiving end|extension-context-invalidated|context invalidated|url-not-allowed/i.test(
      String(closeReason || "")
    );
  }

  function isPageReadyForChat(doc) {
    if (!doc || !doc.querySelectorAll) return false;
    if (typeof doc.readyState === "string" && doc.readyState && doc.readyState !== "complete") {
      return false;
    }
    if (isHumanCheck(doc) || isLoggedOut(doc)) return false;
    try {
      const splash = doc.querySelector && doc.querySelector('[data-testid="splash-screen"]');
      if (splash && isElementVisible(splash)) return false;
    } catch (_) {}
    const els = Array.from(doc.querySelectorAll(COMPOSER_SEL));
    for (const el of els) {
      const disabled =
        !!el.disabled ||
        el.getAttribute?.("aria-disabled") === "true" ||
        el.getAttribute?.("contenteditable") === "false";
      if (!disabled && isElementVisible(el)) return true;
    }
    return false;
  }

  // ──────────────────────────────────────────────────────────────
  // 2. 浏览器端运行环境（仅当真实处于 chatgpt.com 页面时初始化 UI & WS）
  // ──────────────────────────────────────────────────────────────
  function bootBrowser() {
    if (typeof window === "undefined" || typeof document === "undefined") return;
    if (window.top && window.top !== window) return;
    const host = String((typeof location !== "undefined" && location.hostname) || "").toLowerCase();
    if (!(host === "chatgpt.com" || host.endsWith(".chatgpt.com"))) return;
    if (window.__flowGptUiLoaded) return;
    window.__flowGptUiLoaded = true;

    const gLog = (...a) => console.log("[FlowCue-GPT]", ...a);
    const gWarn = (...a) => console.warn("[FlowCue-GPT]", ...a);
    const gErr = (...a) => console.error("[FlowCue-GPT]", ...a);
    const formatQuotaError = (stage, hit) => {
      const base = String((hit && hit.message) || "触发 ChatGPT 生成配额上限");
      const source = String((hit && hit.source) || "unknown");
      const rule = String((hit && hit.rule) || "unknown");
      const snippet = _clipQuotaSnippet((hit && hit.snippet) || "", 120);
      gWarn(`⛔ 配额拦截 [${stage}/${source}/${rule}]: ${base}${snippet ? ` | 命中=«${snippet}»` : ""}`);
      if (snippet && !base.includes(snippet)) {
        return `${base}（命中:${source}「${_clipQuotaSnippet(snippet, 60)}」）`;
      }
      return source !== "unknown" ? `${base}（来源:${source}）` : base;
    };
    const buildQuotaErrorObj = (stage, hit) => {
      const err = Object.assign(new Error(formatQuotaError(stage, hit)), {
        anomaly: (hit && (hit.reason || hit.anomaly)) || "quota_exceeded",
        hardStop: true,
      });
      if (hit && hit.resetTime) err.resetTime = hit.resetTime;
      if (hit && hit.cooldownHours != null) {
        err.cooldownHours = hit.cooldownHours;
      } else {
        err.cooldownHours = DEFAULT_QUOTA_COOLDOWN_HOURS;
      }
      if (hit && hit.cooldownUntilTs != null) {
        err.cooldownUntilTs = hit.cooldownUntilTs;
      } else {
        err.cooldownUntilTs = Math.round(Date.now() / 1000) + Math.round(DEFAULT_QUOTA_COOLDOWN_HOURS * 3600);
      }
      return err;
    };
    gLog(`ChatGPT 生图自动化脚本 v${GPT_SCRIPT_VERSION} 启动`);

    // ── 2.1 扩展通信桥接 ──
    const extensionCallbacks = new Map();
    const ackedCallbacks = new Set();
    const pendingLocalImageReqs = new Map();
    const pendingResultAcks = new Map();
    const NON_RETRYABLE = new Set(["download", "closeBrowser", "focusMyTab", "keepTabAwake", "nativeFileInputUpload", "nativeFileDrag"]);

    function delay(ms) {
      if (typeof window.__flowDelay === "function" && window.__flowKeepAwakeActive) {
        return window.__flowDelay(ms);
      }
      return new Promise((r) => setTimeout(r, ms));
    }

    function setKeepAwake(enabled) {
      try {
        if (typeof window.__flowSetKeepAwake === "function") {
          window.__flowSetKeepAwake(!!enabled);
        }
      } catch (_) {}
      if (enabled) {
        sendToExtension("keepTabAwake", {}).catch(() => {});
      }
    }

    function sendToExtension(action, data = {}) {
      return new Promise((resolve) => {
        const callbackId = "gpt_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
        let t1 = null, t2 = null, tOut = null, settled = false;
        const finish = (resp) => {
          if (settled) return;
          settled = true;
          extensionCallbacks.delete(callbackId);
          ackedCallbacks.delete(callbackId);
          if (t1) clearTimeout(t1);
          if (t2) clearTimeout(t2);
          if (tOut) clearTimeout(tOut);
          resolve(resp || {});
        };
        extensionCallbacks.set(callbackId, finish);
        const postPayload = () => {
          if (!extensionCallbacks.has(callbackId)) return;
          try {
            const targetOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
            window.postMessage({ sender: "flow-main", callbackId, payload: { action, ...data } }, targetOrigin);
          } catch (e) {
            finish({ error: String(e?.message || e) });
          }
        };
        postPayload();
        if (!NON_RETRYABLE.has(action)) {
          t1 = setTimeout(() => { if (extensionCallbacks.has(callbackId) && !ackedCallbacks.has(callbackId)) postPayload(); }, 800);
          t2 = setTimeout(() => { if (extensionCallbacks.has(callbackId) && !ackedCallbacks.has(callbackId)) postPayload(); }, 2500);
        }
        const timeoutMs = (action === "nativeFileInputUpload" || action === "nativeFileDrag")
          ? 30000
          : (action === "fetchImageDataUrl" ? 120000 : (action === "readLocalImage" ? 20000 : 15000));
        tOut = setTimeout(() => finish({ error: `扩展通信超时 (${action})` }), timeoutMs);
      });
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
      }
    });

    // ── 2.2 状态与设置 ──
    const SETTINGS_KEY = "flowcue_gpt_ui_settings_v1";
    const uiSettings = {
      createImage: true,
      webSearch: false,
      autoNudge: true,
    };
    try {
      const saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "{}");
      if (typeof saved.createImage === "boolean") uiSettings.createImage = saved.createImage;
      if (typeof saved.webSearch === "boolean") uiSettings.webSearch = saved.webSearch;
      if (typeof saved.autoNudge === "boolean") uiSettings.autoNudge = saved.autoNudge;
    } catch (_) {}
    function persistUiSettings() {
      try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(uiSettings)); } catch (_) {}
    }

    let isRunning = false;
    let isStopRequested = false;
    let currentBatchId = "";
    let statusMessage = "待命中 · 等待桌面端派发任务";
    let wsConnected = false;

    // ── 2.3 圆形「G」悬浮按钮与控制抽屉 ──
    let fabEl = null;
    let dotEl = null;
    let drawerEl = null;
    let statusLbl = null;
    let wsBadgeEl = null;
    let idBadgeEl = null;
    let chkCreateImg = null;
    let chkWebSearch = null;
    let chkAutoNudge = null;
    let btnStopBatch = null;

    function updateUiStatus() {
      if (dotEl) {
        dotEl.style.background = isRunning
          ? "#F59E0B"
          : (lastReportedLoggedIn === false ? "#DC2626" : (wsConnected ? "#22C55E" : "#EF4444"));
      }
      if (wsBadgeEl) {
        wsBadgeEl.textContent = wsConnected ? "🟢 桌面端已连接" : "🔴 桌面端未连接";
        wsBadgeEl.style.color = wsConnected ? "#047857" : "#B91C1C";
      }
      if (statusLbl) {
        statusLbl.textContent = statusMessage;
      }
      if (btnStopBatch) {
        btnStopBatch.disabled = !isRunning;
        btnStopBatch.style.opacity = isRunning ? "1" : "0.45";
      }
      if (chkCreateImg) chkCreateImg.checked = !!uiSettings.createImage;
      if (chkWebSearch) chkWebSearch.checked = !!uiSettings.webSearch;
      if (chkAutoNudge) chkAutoNudge.checked = !!uiSettings.autoNudge;
    }

    function ensureGptUiMounted() {
      if (!document.body && !document.documentElement) return;
      if (document.getElementById("flowcue-gpt-fab")) return;
      const parent = document.body || document.documentElement;

      fabEl = document.createElement("div");
      fabEl.id = "flowcue-gpt-fab";
      fabEl.title = "FlowCue GPT 生图控制台";
      fabEl.style.cssText =
        "position:fixed !important;bottom:26px !important;right:24px !important;width:48px !important;height:48px !important;" +
        "border-radius:50% !important;background:linear-gradient(135deg,#10A37F,#0F766E) !important;color:#FFFFFF !important;" +
        "font-family:system-ui,-apple-system,sans-serif !important;font-weight:800 !important;font-size:21px !important;" +
        "display:flex !important;align-items:center !important;justify-content:center !important;cursor:pointer !important;" +
        "box-shadow:0 6px 20px rgba(15,118,110,0.45) !important;border:2px solid rgba(255,255,255,0.65) !important;" +
        "z-index:2147483635 !important;user-select:none !important;";
      fabEl.textContent = "G";

      dotEl = document.createElement("span");
      dotEl.style.cssText =
        "position:absolute;top:-1px;right:-1px;width:12px;height:12px;border-radius:50%;" +
        "background:#EF4444;border:2px solid #FFFFFF;box-sizing:border-box;";
      fabEl.appendChild(dotEl);

      drawerEl = document.createElement("div");
      drawerEl.id = "flowcue-gpt-panel";
      drawerEl.style.cssText =
        "position:fixed !important;bottom:84px !important;right:24px !important;width:300px !important;" +
        "background:#FFFFFF !important;color:#1F2937 !important;border-radius:12px !important;" +
        "border:1px solid #D1D5DB !important;box-shadow:0 14px 36px rgba(0,0,0,0.22) !important;" +
        "padding:12px 14px !important;z-index:2147483636 !important;display:none !important;" +
        "font-family:system-ui,-apple-system,sans-serif !important;font-size:12px !important;";

      drawerEl.innerHTML =
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;">' +
          '<strong style="font-size:13px;color:#0F766E;">🎨 FlowCue GPT 生图</strong>' +
          '<button id="fc-gpt-close" style="border:none;background:transparent;cursor:pointer;font-size:14px;color:#6B7280;">✕</button>' +
        '</div>' +
        '<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;padding:4px 8px;background:#F3F4F6;border-radius:6px;">' +
          '<span id="fc-gpt-ws" style="font-weight:bold;">🔴 桌面端未连接</span>' +
          '<span id="fc-gpt-id" style="color:#4B5563;font-family:monospace;">-</span>' +
        '</div>' +
        '<label style="display:flex;align-items:center;gap:6px;margin:5px 0;cursor:pointer;">' +
          '<input id="fc-gpt-create-img" type="checkbox"> <span>🖼️ 自动选择「创建图像」工具</span>' +
        '</label>' +
        '<label style="display:flex;align-items:center;gap:6px;margin:5px 0;cursor:pointer;">' +
          '<input id="fc-gpt-web-search" type="checkbox"> <span>🌐 同时启用「网页搜索」</span>' +
        '</label>' +
        '<label style="display:flex;align-items:center;gap:6px;margin:5px 0 8px;cursor:pointer;">' +
          '<input id="fc-gpt-auto-nudge" type="checkbox"> <span>🔁 仅文字回复时自动补发一次</span>' +
        '</label>' +
        '<div id="fc-gpt-status" style="padding:6px 8px;background:#ECFDF5;color:#065F46;border-radius:6px;margin-bottom:8px;line-height:1.4;word-break:break-word;">待命中</div>' +
        '<div style="display:flex;gap:6px;">' +
          '<button id="fc-gpt-stop" style="flex:1;padding:6px 10px;border:none;border-radius:6px;background:#DC2626;color:#fff;font-weight:bold;cursor:pointer;">⏹ 停止当前批次</button>' +
        '</div>';

      parent.appendChild(fabEl);
      parent.appendChild(drawerEl);

      wsBadgeEl = drawerEl.querySelector("#fc-gpt-ws");
      idBadgeEl = drawerEl.querySelector("#fc-gpt-id");
      statusLbl = drawerEl.querySelector("#fc-gpt-status");
      chkCreateImg = drawerEl.querySelector("#fc-gpt-create-img");
      chkWebSearch = drawerEl.querySelector("#fc-gpt-web-search");
      chkAutoNudge = drawerEl.querySelector("#fc-gpt-auto-nudge");
      btnStopBatch = drawerEl.querySelector("#fc-gpt-stop");

      fabEl.addEventListener("click", () => {
        drawerEl.style.display = drawerEl.style.display === "none" ? "block" : "none";
      });
      drawerEl.querySelector("#fc-gpt-close").addEventListener("click", () => {
        drawerEl.style.display = "none";
      });
      chkCreateImg.addEventListener("change", () => { uiSettings.createImage = chkCreateImg.checked; persistUiSettings(); });
      chkWebSearch.addEventListener("change", () => { uiSettings.webSearch = chkWebSearch.checked; persistUiSettings(); });
      chkAutoNudge.addEventListener("change", () => { uiSettings.autoNudge = chkAutoNudge.checked; persistUiSettings(); });
      btnStopBatch.addEventListener("click", () => {
        isStopRequested = true;
        statusMessage = "已请求停止，当前步骤结束后中止...";
        updateUiStatus();
      });

      updateUiStatus();
    }

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", ensureGptUiMounted, { once: true });
    } else {
      ensureGptUiMounted();
    }
    setInterval(() => {
      if (!document.hidden) ensureGptUiMounted();
    }, 5000);

    // ── 2.4 ChatGPT 页面操作步骤 ──
    function tryExtractUserEmail() {
      try {
        const scripts = Array.from(document.querySelectorAll('script'));
        for (const s of scripts) {
          const t = s.textContent || "";
          if (t.includes('"email"') && t.length < 150000) {
            const m = /"email"\s*:\s*"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"/.exec(t);
            if (m) return m[1].toLowerCase();
          }
        }
      } catch (_) {}
      return "";
    }

    async function waitForPageReady(timeoutMs = 90000, onStatus = null) {
      const deadline = Date.now() + timeoutMs;
      let stableHits = 0;
      let lastReportAt = 0;
      while (Date.now() < deadline) {
        if (isStopRequested) throw Object.assign(new Error("已停止"), { anomaly: "stopped" });
        if (isHumanCheck(document)) throw Object.assign(new Error("检测到人机验证"), { anomaly: "human_check", hardStop: true });
        const loginStWait = detectChatGptLoginState(document);
        if (loginStWait.loggedIn === false) {
          throw Object.assign(new Error(loginStWait.reason || "ChatGPT 页面未登录"), {
            anomaly: "logged_out",
            hardStop: true,
            loggedIn: false,
            loginReason: loginStWait.reason || "ChatGPT 页面未登录",
          });
        }
        if (isPageReadyForChat(document)) {
          stableHits += 1;
          if (stableHits >= 2) {
            await delay(600);
            return true;
          }
        } else {
          stableHits = 0;
          if (onStatus && Date.now() - lastReportAt >= 3000) {
            lastReportAt = Date.now();
            try { onStatus("页面仍在加载中，等待 ChatGPT 完全就绪..."); } catch (_) {}
          }
        }
        await delay(500);
      }
      throw new Error("等待 ChatGPT 页面加载就绪超时");
    }

    async function waitForComposer(timeoutMs = 30000) {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        if (isStopRequested) throw Object.assign(new Error("已停止"), { anomaly: "stopped" });
        if (isHumanCheck(document)) throw Object.assign(new Error("检测到人机验证"), { anomaly: "human_check", hardStop: true });
        const loginStComp = detectChatGptLoginState(document);
        if (loginStComp.loggedIn === false) {
          throw Object.assign(new Error(loginStComp.reason || "ChatGPT 页面未登录"), {
            anomaly: "logged_out",
            hardStop: true,
            loggedIn: false,
            loginReason: loginStComp.reason || "ChatGPT 页面未登录",
          });
        }
        const els = Array.from(document.querySelectorAll(COMPOSER_SEL));
        for (const el of els) {
          const disabled = !!el.disabled || el.getAttribute("aria-disabled") === "true" || el.getAttribute("contenteditable") === "false";
          if (!disabled && isElementVisible(el)) return el;
        }
        await delay(300);
      }
      throw new Error("未找到 ChatGPT 输入框");
    }

    async function clearComposerStaleState() {
      const REMOVE_RE = /remove|delete|移除|删除|取消附件|移除文件|移除图片|删除文件|remove\s*(?:file|image|attachment)/i;
      const REMOVE_EXCLUDE_RE = /voice|语音|dictat|听写|stop|停止|clear\s*prompt|清空|think|思考|reason|推理|search|搜索|canvas|画布|deep\s*research|深度研究|create\s*image|创建图像|study|学习/i;
      for (let round = 0; round < 6; round++) {
        const snap = snapshotComposerAttachments(document);
        const totalAtt = (snap.previewImgs || 0) + (snap.bgThumbs || 0) + (snap.removeBtns || 0) + (snap.chips || 0) + (snap.skeletonTiles || 0);
        if (totalAtt === 0) break;
        const composer = findVisibleComposer(document);
        const form = (composer && composer.closest && composer.closest("form")) || document.querySelector("form");
        const roots = [form, ...Array.from(document.querySelectorAll('[data-composer-attachments], [data-testid*="attachment"]'))].filter(Boolean);
        let clickedAny = false;
        for (const root of roots) {
          for (const btn of Array.from(root.querySelectorAll("button"))) {
            if (!btn || !isElementVisible(btn)) continue;
            try {
              if (typeof btn.closest === "function" && btn.closest("[data-pill]")) continue;
            } catch (_) {}
            const label = [
              btn.getAttribute?.("aria-label") || "",
              btn.getAttribute?.("title") || "",
              btn.getAttribute?.("data-testid") || "",
            ].filter(Boolean).join(" ");
            if (label && REMOVE_RE.test(label) && !REMOVE_EXCLUDE_RE.test(label)) {
              try { btn.click(); clickedAny = true; } catch (_) {}
            }
          }
        }
        if (!clickedAny) break;
        await delay(280);
      }
      try {
        const comp = Array.from(document.querySelectorAll(COMPOSER_SEL)).find((el) => isElementVisible(el));
        if (comp) {
          if (comp.tagName === "TEXTAREA" || comp.tagName === "INPUT") {
            if (String(comp.value || "").trim()) {
              comp.value = "";
              comp.dispatchEvent(new Event("input", { bubbles: true }));
            }
          } else if (String(comp.innerText || comp.textContent || "").trim()) {
            comp.innerText = "";
            comp.dispatchEvent(new Event("input", { bubbles: true }));
          }
        }
      } catch (_) {}
    }

    async function openNewChat(opts = {}) {
      const isFirstTask = !!(opts && opts.isFirstTask);
      const onStatus = opts && typeof opts.onStatus === "function" ? opts.onStatus : null;
      await waitForPageReady(isFirstTask ? 90000 : 45000, onStatus);

      const prevPath = String((location && location.pathname) || "/");
      const getCleanInfo = () => isCleanNewChatState(document, String((location && location.pathname) || "/"), prevPath);
      const hasComposerAttachments = () => {
        const s = snapshotComposerAttachments(document);
        return (s.previewImgs || 0) + (s.bgThumbs || 0) + (s.removeBtns || 0) + (s.chips || 0) + (s.skeletonTiles || 0) > 0;
      };

      await clearComposerStaleState();
      if (getCleanInfo().clean && !hasComposerAttachments()) {
        return;
      }

      const SPA_NEW_CHAT_SELS = [
        '[data-testid="create-new-chat-button"]',
        '[data-testid="sidebar-new-chat-button"]',
        '[data-testid="new-chat-button"]',
        'button[aria-label*="新聊天"]',
        'button[aria-label*="新对话"]',
        'button[aria-label*="New chat"]',
        'a[data-testid*="new-chat"]',
        'a[aria-label*="新聊天"]',
        'a[aria-label*="New chat"]',
        'header a[href="/"]',
        'nav a[href="/"]',
      ];

      const triggerNewChatClick = async () => {
        for (const sel of SPA_NEW_CHAT_SELS) {
          const cand = Array.from(document.querySelectorAll(sel)).find((el) => isElementVisible(el));
          if (cand) {
            cand.click();
            return true;
          }
        }
        const fallback = Array.from(document.querySelectorAll("button, a")).find((el) => {
          const t = String(el.getAttribute("aria-label") || el.innerText || "").trim();
          return /^(新聊天|新对话|New chat)$/i.test(t) && isElementVisible(el);
        });
        if (fallback) {
          fallback.click();
          return true;
        }
        // 尝试先展开折叠侧边栏后再点击「新聊天」
        const openSb = Array.from(document.querySelectorAll(
          '[data-testid="open-sidebar-button"], button[aria-label*="打开边栏"], button[aria-label*="Open sidebar"]'
        )).find((el) => isElementVisible(el));
        if (openSb) {
          openSb.click();
          await delay(450);
          for (const sel of SPA_NEW_CHAT_SELS) {
            const cand = Array.from(document.querySelectorAll(sel)).find((el) => isElementVisible(el));
            if (cand) {
              cand.click();
              return true;
            }
          }
        }
        try {
          const target = document.activeElement || document.body || document;
          target.dispatchEvent(new KeyboardEvent("keydown", {
            key: "O",
            code: "KeyO",
            keyCode: 79,
            which: 79,
            ctrlKey: true,
            shiftKey: true,
            bubbles: true,
            cancelable: true,
          }));
          await delay(900);
          if (getCleanInfo().clean) return true;
        } catch (_) {}
        const hrefHome = Array.from(document.querySelectorAll('a[href="/"]')).find((el) => isElementVisible(el));
        if (hrefHome) {
          hrefHome.click();
          return true;
        }
        return false;
      };

      await triggerNewChatClick();

      const startAt = Date.now();
      const deadline = startAt + 25000;
      let retriedAt5s = false;
      let retriedAt12s = false;
      while (Date.now() < deadline) {
        if (isStopRequested) throw Object.assign(new Error("已停止"), { anomaly: "stopped" });
        await delay(350);
        const st = getCleanInfo();
        if (st.clean && isPageReadyForChat(document)) {
          await clearComposerStaleState();
          if (!hasComposerAttachments()) {
            await delay(500);
            return;
          }
        }
        const elapsed = Date.now() - startAt;
        if (!retriedAt5s && elapsed >= 5000) {
          retriedAt5s = true;
          await triggerNewChatClick();
        } else if (!retriedAt12s && elapsed >= 12000) {
          retriedAt12s = true;
          await triggerNewChatClick();
        }
      }

      // 防串图硬闸门：若旧对话气泡/图片或旧参考图附件依然停留在页面上，严禁继续在旧对话里执行下一条任务！
      await clearComposerStaleState();
      const finalSt = getCleanInfo();
      const finalAtt = snapshotComposerAttachments(document);
      const stillHasAtt = (finalAtt.previewImgs || 0) + (finalAtt.bgThumbs || 0) + (finalAtt.removeBtns || 0) + (finalAtt.chips || 0) + (finalAtt.skeletonTiles || 0) > 0;
      if (!finalSt.clean || stillHasAtt) {
        const diagStr = `path=${prevPath}->${location.pathname} | user=${finalSt.userCount} asst=${finalSt.assistantCount} genImg=${finalSt.genImgCount} onOld=${finalSt.onOldConv} | att={img:${finalAtt.previewImgs},bg:${finalAtt.bgThumbs},rm:${finalAtt.removeBtns},chip:${finalAtt.chips},skel:${finalAtt.skeletonTiles}}`;
        gWarn(`未能切换到干净的新对话，已拦截下一条任务执行以防跨任务串图 [${diagStr}]`);
        throw Object.assign(
          new Error(
            stillHasAtt
              ? `输入框残留上一条任务的参考图附件且无法清空（${diagStr}），已拦截发送以防串图`
              : `未能切换到干净的新对话（${diagStr}），已拦截执行以防串图`
          ),
          { anomaly: "new_chat_failed", hardStop: true }
        );
      }
      await waitForComposer(20000);
    }

    function getComposerReactFiber(node) {
      if (!node || typeof node !== "object") return null;
      const keys = Object.keys(node);
      for (const k of keys) {
        if (k.startsWith("__reactFiber$") || k.startsWith("__reactInternalInstance$")) {
          return node[k];
        }
      }
      return null;
    }

    async function selectImageTools(opts = {}) {
      const wantCreateImage = opts.createImage !== false;
      const wantWebSearch = !!opts.webSearch;
      if (!wantCreateImage && !wantWebSearch) return true;

      const wantHints = [];
      if (wantWebSearch) wantHints.push("search");
      if (wantCreateImage) wantHints.push("picture_v2");

      // 1) 优先通过 React Fiber 切换 systemHints（与 G生图 同源策略，免菜单闪烁）
      const addCtxBtn = document.querySelector('button[data-composer-navigation-target="add-context"]');
      if (addCtxBtn) {
        let cur = getComposerReactFiber(addCtxBtn);
        for (let i = 0; i < 30 && cur; i++) {
          const mp = cur.memoizedProps;
          if (mp && typeof mp.onSystemHintsChange === "function" && Array.isArray(mp.selectedSystemHints)) {
            const curHints = mp.selectedSystemHints;
            const same = curHints.length === wantHints.length && wantHints.every((h) => curHints.includes(h));
            if (!same) {
              try {
                mp.onSystemHintsChange(wantHints);
                await delay(300);
              } catch (_) {}
            }
            return true;
          }
          cur = cur.return;
        }
      }

      // 2) 检查底部是否已存在对应 pill
      const existingCreatePill = document.querySelector('[data-pill="image"], button[aria-label*="创建图像"], button[aria-label*="Create image"]');
      if (wantCreateImage && existingCreatePill && !wantWebSearch) {
        return true;
      }

      // 3) DOM 回退：点开「+」菜单选择工具
      const plusBtn = addCtxBtn || document.querySelector('button[data-testid="composer-plus-btn"], form button[aria-label*="添加"], form button[aria-label*="Add"]');
      if (plusBtn && isElementVisible(plusBtn)) {
        plusBtn.click();
        await delay(350);
        const menuItems = Array.from(document.querySelectorAll('[role="menuitem"], [role="menuitemcheckbox"], [role="option"], button'));
        const clickItem = (re) => {
          const hit = menuItems.find((el) => re.test(String(el.innerText || el.textContent || "").trim()) && isElementVisible(el));
          if (hit) {
            hit.click();
            return true;
          }
          return false;
        };
        if (wantCreateImage) {
          clickItem(/^(创建图像|Create image|生成图片|图像)$/i);
          await delay(250);
        }
        if (wantWebSearch) {
          if (document.querySelector('[role="menu"]') == null && isElementVisible(plusBtn)) {
            plusBtn.click();
            await delay(300);
          }
          clickItem(/^(网页搜索|Web search|搜索)$/i);
          await delay(250);
        }
      }
      return true;
    }

    function dataUrlToFileObj(dataUrl, fallbackName = "ref.png") {
      try {
        const s = String(dataUrl || "");
        const comma = s.indexOf(",");
        if (comma < 0) return null;
        const header = s.slice(0, comma);
        const b64 = s.slice(comma + 1);
        const mimeMatch = /^data:([^;]+);base64$/i.exec(header);
        const mime = (mimeMatch && mimeMatch[1]) || "image/png";
        const bin = atob(b64);
        const len = bin.length;
        const u8 = new Uint8Array(len);
        for (let i = 0; i < len; i++) u8[i] = bin.charCodeAt(i);
        return new File([u8], String(fallbackName || "ref.png"), { type: mime });
      } catch (_) {
        return null;
      }
    }

    function requestDesktopLocalImage(filePath, timeoutMs = 15000) {
      return new Promise((resolve) => {
        if (!socket || socket.readyState !== 1) {
          resolve({ success: false, error: "桌面端 WebSocket 未连接" });
          return;
        }
        const reqId = "gpt_img_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
        let settled = false;
        const finish = (resp) => {
          if (settled) return;
          settled = true;
          pendingLocalImageReqs.delete(reqId);
          clearTimeout(timer);
          resolve(resp || { success: false, error: "无响应" });
        };
        const timer = setTimeout(() => finish({ success: false, error: "桌面端读图超时" }), timeoutMs);
        pendingLocalImageReqs.set(reqId, finish);
        const sent = sendWs({ type: "read_local_image", request_id: reqId, path: String(filePath || "") });
        if (!sent) finish({ success: false, error: "桌面端 WebSocket 发送失败" });
      });
    }

    async function loadLocalImageFiles(paths = []) {
      const files = [];
      const errors = [];
      for (let i = 0; i < paths.length; i++) {
        const p = paths[i];
        const fallbackName = p.split(/[\\/]/).pop() || `ref_${i + 1}.png`;
        let fileObj = null;
        // 优先走 FlowCue 桌面端 WebSocket 直传（不依赖 Chrome file:// 权限，即使打开 F12 也可用；高并发波次支持自动重试一次）
        for (let attempt = 0; attempt < 2 && !fileObj; attempt++) {
          try {
            const wsRes = await requestDesktopLocalImage(p, 30000);
            if (wsRes && wsRes.success && wsRes.data_url) {
              fileObj = dataUrlToFileObj(wsRes.data_url, wsRes.name || fallbackName);
              break;
            } else if (wsRes && wsRes.error) {
              if (attempt === 1) errors.push(`desktop_ws(${fallbackName}): ${wsRes.error}`);
            }
          } catch (e) {
            if (attempt === 1) errors.push(`desktop_ws(${fallbackName}): ${String(e?.message || e)}`);
          }
          if (!fileObj && attempt === 0) await delay(400);
        }
        // 备用：扩展后台 file:// 读取
        if (!fileObj) {
          try {
            const bgRes = await sendToExtension("readLocalImage", { path: p });
            if (bgRes && bgRes.ok && bgRes.dataUrl) {
              fileObj = dataUrlToFileObj(bgRes.dataUrl, bgRes.name || fallbackName);
            } else if (bgRes && bgRes.error) {
              errors.push(`readLocalImage(${fallbackName}): ${bgRes.error}`);
            }
          } catch (e) {
            errors.push(`readLocalImage(${fallbackName}): ${String(e?.message || e)}`);
          }
        }
        if (fileObj) files.push(fileObj);
      }
      return { files, errors };
    }

    async function uploadLocalImages(paths = [], opts = {}) {
      const cleanPaths = dedupeUploadPaths(paths);
      if (!cleanPaths.length) return true;
      const uploadTimeoutMs = resolveUploadTimeoutMs(opts && opts.uploadTimeoutMs);
      const onStatus = opts && typeof opts.onStatus === "function" ? opts.onStatus : null;

      const checkFatalUploadState = () => {
        if (isStopRequested) throw Object.assign(new Error("已停止"), { anomaly: "stopped" });
        if (isHumanCheck(document)) throw Object.assign(new Error("检测到人机验证"), { anomaly: "human_check", hardStop: true });
        const loginStUp = detectChatGptLoginState(document);
        if (loginStUp.loggedIn === false) {
          throw Object.assign(new Error(loginStUp.reason || "ChatGPT 页面未登录"), {
            anomaly: "logged_out",
            hardStop: true,
            loggedIn: false,
            loginReason: loginStUp.reason || "ChatGPT 页面未登录",
          });
        }
        const bodyTxt = getNonComposerAlertText(document);
        const explicitAlertTxt = getExplicitAlertBannerText(document);
        const combinedAlertTxt = [bodyTxt, explicitAlertTxt].filter(Boolean).join("\n");
        const refuseErr = detectContentRefusal(explicitAlertTxt);
        if (refuseErr && !detectQuotaExceeded(explicitAlertTxt) && !extractUploadQuotaLimitInfo(explicitAlertTxt)) {
          throw Object.assign(new Error(refuseErr), { anomaly: "content_refusal", hardStop: false, skipOnly: true });
        }
        const quotaHit = matchQuotaAcrossSources({
          explicitAlertText: explicitAlertTxt,
          pageAlertText: bodyTxt,
        });
        if (quotaHit) {
          throw buildQuotaErrorObj("upload", quotaHit);
        }
        const upErr = detectUploadLimit(combinedAlertTxt);
        if (upErr) throw Object.assign(new Error(upErr), { anomaly: "upload_failed", hardStop: false });
      };

      const isFatalUploadErr = (e) => !!(
        e && (
          e.hardStop ||
          e.skipOnly ||
          e.anomaly === "stopped" ||
          e.anomaly === "human_check" ||
          e.anomaly === "logged_out" ||
          e.anomaly === "not_logged_in" ||
          e.anomaly === "quota_exceeded" ||
          e.anomaly === "upload_quota_exceeded" ||
          e.anomaly === "upload_limit"
        )
      );

      const readUploadNet = () => {
        const s = (typeof window !== "undefined" && window.__flowGptUploadNet) || null;
        return {
          startedCount: Number(s && s.startedCount) || 0,
          inFlightCount: Number(s && s.inFlightCount) || 0,
          completedCount: Number(s && s.completedCount) || 0,
          failedCount: Number(s && s.failedCount) || 0,
        };
      };

      const beforeSnap = snapshotComposerAttachments(document);
      const beforeSpinners = countUploadingSpinners(document);
      const beforeNet = readUploadNet();
      const beforeState = {
        snap: beforeSnap,
        spinners: beforeSpinners,
        netStarted: beforeNet.startedCount,
        netCompleted: beforeNet.completedCount,
        formHeight: beforeSnap.formHeight || 0,
        sendBtnReady: !!beforeSnap.sendBtnReady,
      };

      const checkAcceptedNow = (inputConsumed = false) => {
        const curSnap = snapshotComposerAttachments(document);
        const curSpinners = countUploadingSpinners(document);
        const curNet = readUploadNet();
        return detectUploadChannelAccepted(beforeState, curSnap, curNet, curSpinners, inputConsumed);
      };

      // 只要网络上传/DOM占位/灰格/表单增高/发送钮激活 任一真实信号命中，立即锁死当前通道，绝对不再触发下一通道重复上传！
      // 注意：仅凭 input.files 被清空 (input_consumed) 绝不判为已接收——若清空后 2.5s 仍无任何 DOM/网络反应，立即提早退出并切换备用通道！
      const waitForAttachmentAppear = async (timeoutMs = 4500, isInputConsumedFn = null) => {
        const startAt = Date.now();
        let end = startAt + timeoutMs;
        let shortenedForEmptyInput = false;
        while (Date.now() < end) {
          checkFatalUploadState();
          const acc = checkAcceptedNow(false);
          if (acc.accepted) {
            return acc;
          }
          const consumed = typeof isInputConsumedFn === "function" ? !!isInputConsumedFn() : false;
          if (consumed && !shortenedForEmptyInput) {
            shortenedForEmptyInput = true;
            // onChange 已同步清掉 inp.files，若真是有效上传 2.2s 内必会出现 DOM 占位或网络请求；否则立刻放行给下一通道
            end = Math.min(end, Date.now() + 2200);
          }
          await delay(180);
        }
        checkFatalUploadState();
        return checkAcceptedNow(false);
      };

      const buildDataTransfer = (fileObjs) => {
        const dt = new DataTransfer();
        for (const f of fileObjs) dt.items.add(f);
        return dt;
      };

      const assignInputFiles = (inp, dt) => {
        const nativeFilesSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement?.prototype || {}, "files")?.set;
        if (typeof nativeFilesSetter === "function") {
          try {
            nativeFilesSetter.call(inp, dt.files);
            return;
          } catch (_) {}
        }
        inp.files = dt.files;
      };

      let attached = false;
      let usedChannel = "";
      let acceptedReason = "";
      let debuggerUnavailable = false;
      const triedChannels = [];
      const errors = [];

      const markIfAlreadyAccepted = (prevLabel) => {
        checkFatalUploadState();
        const acc = checkAcceptedNow(false);
        if (acc.accepted) {
          attached = true;
          usedChannel = prevLabel || (triedChannels[triedChannels.length - 1] || "delayed_prev");
          acceptedReason = acc.reason;
          return true;
        }
        return false;
      };

      // 预先读取本地文件字节（桌面 WS -> 扩展 file://），供 DataTransfer 控件注入 / Paste / Drop 通道复用
      const { files: fileObjs, errors: loadErrors } = await loadLocalImageFiles(cleanPaths);
      if (loadErrors.length) errors.push(...loadErrors);

      const tryChannelsFrom = async (skipDtInput = false) => {
        // 通道 1：DataTransfer 直接注入最高优先级可见 <input type="file">
        // 防重复关键：仅向当前可见表单内控件发 1 次 change；若首控件无任何 DOM/网络反应才尝试次控件，绝不连轰 4 个！
        if (!skipDtInput && !attached && fileObjs.length === cleanPaths.length) {
          const allCandidates = rankFileInputs(document);
          const candidates = allCandidates.slice(0, 2);
          for (let ci = 0; ci < candidates.length && !attached; ci++) {
            if (ci > 0 && markIfAlreadyAccepted(`dt_input#${ci - 1}`)) break;
            const inp = candidates[ci];
            triedChannels.push(`dt_input#${ci}`);
            try {
              try { inp.value = ""; } catch (_) {}
              try {
                if (inp._valueTracker && typeof inp._valueTracker.setValue === "function") {
                  inp._valueTracker.setValue(`__fc_reset_${Date.now()}_${ci}`);
                }
              } catch (_) {}
              const dt = buildDataTransfer(fileObjs);
              assignInputFiles(inp, dt);
              const assignedCount = (inp.files && inp.files.length) || 0;
              inp.dispatchEvent(new Event("change", { bubbles: true }));
              const checkConsumed = () => assignedCount > 0 && ((inp.files && inp.files.length) || 0) === 0;
              const acc = await waitForAttachmentAppear(ci === 0 ? 4500 : 3200, checkConsumed);
              if (acc.accepted) {
                attached = true;
                usedChannel = `dt_input#${ci}`;
                acceptedReason = acc.reason;
                break;
              }
            } catch (e) {
              if (isFatalUploadErr(e)) throw e;
              errors.push(`dt_input#${ci}: ${String(e?.message || e)}`);
            }
          }
        }

        // 通道 2：向当前可见 #prompt-textarea 派发 ClipboardEvent("paste")（SPA 切换新对话后最稳定！）
        if (!attached && fileObjs.length === cleanPaths.length && !markIfAlreadyAccepted()) {
          const composer = findVisibleComposer(document);
          if (composer) {
            triedChannels.push("paste_composer");
            try {
              composer.focus();
              await delay(120);
              if (!markIfAlreadyAccepted()) {
                const dt = buildDataTransfer(fileObjs);
                let ev;
                try {
                  ev = new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData: dt });
                } catch (_) {
                  ev = new Event("paste", { bubbles: true, cancelable: true });
                }
                if (!ev.clipboardData || !ev.clipboardData.files || ev.clipboardData.files.length !== fileObjs.length) {
                  try { Object.defineProperty(ev, "clipboardData", { value: dt, configurable: true }); } catch (_) {}
                }
                composer.dispatchEvent(ev);
                const acc = await waitForAttachmentAppear(4500);
                if (acc.accepted) {
                  attached = true;
                  usedChannel = "paste_composer";
                  acceptedReason = acc.reason;
                }
              }
            } catch (e) {
              if (isFatalUploadErr(e)) throw e;
              errors.push(`paste_composer: ${String(e?.message || e)}`);
            }
          }
        }

        // 通道 3：向当前可见输入框 / <form> 派发合成 DragEvent("dragenter" -> "dragover" -> "drop")
        if (!attached && fileObjs.length === cleanPaths.length && !markIfAlreadyAccepted()) {
          const composer = findVisibleComposer(document);
          const dropTarget = (composer && composer.closest && composer.closest("form")) || composer || document.querySelector("form");
          if (dropTarget) {
            triedChannels.push("dt_drop_form");
            try {
              const dt = buildDataTransfer(fileObjs);
              const mkDrag = (type) => {
                let ev;
                try {
                  ev = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt });
                } catch (_) {
                  ev = new Event(type, { bubbles: true, cancelable: true });
                }
                if (!ev.dataTransfer || !ev.dataTransfer.files || ev.dataTransfer.files.length !== fileObjs.length) {
                  try { Object.defineProperty(ev, "dataTransfer", { value: dt, configurable: true }); } catch (_) {}
                }
                return ev;
              };
              dropTarget.dispatchEvent(mkDrag("dragenter"));
              await delay(80);
              dropTarget.dispatchEvent(mkDrag("dragover"));
              await delay(80);
              dropTarget.dispatchEvent(mkDrag("drop"));
              const acc = await waitForAttachmentAppear(4500);
              if (acc.accepted) {
                attached = true;
                usedChannel = "dt_drop_form";
                acceptedReason = acc.reason;
              }
            } catch (e) {
              if (isFatalUploadErr(e)) throw e;
              errors.push(`dt_drop_form: ${String(e?.message || e)}`);
            }
          }
        }

        // 通道 4：chrome.debugger 原生 DOM.setFileInputFiles
        // 防重复关键：DOM.setFileInputFiles 在 Chromium 内核已自动派发原生 input+change！严禁无条件再次手发 change 造成双倍重复上传！
        if (!attached && !markIfAlreadyAccepted()) {
          let candidates = rankFileInputs(document);
          if (!candidates.length) {
            const inputDeadline = Date.now() + 6000;
            while (!candidates.length && Date.now() < inputDeadline) {
              if (markIfAlreadyAccepted()) break;
              await delay(300);
              candidates = rankFileInputs(document);
            }
          }
          if (!attached && candidates.length) {
            const inputEl = candidates[0];
            triedChannels.push("cdp_input#0");
            for (const oldEl of Array.from(document.querySelectorAll('input[data-flowcue-upload-target="1"]'))) {
              oldEl.removeAttribute("data-flowcue-upload-target");
            }
            try { inputEl.value = ""; } catch (_) {}
            inputEl.setAttribute("data-flowcue-upload-target", "1");
            let cdpRes = null;
            try {
              cdpRes = await sendToExtension("nativeFileInputUpload", {
                paths: cleanPaths,
                selector: 'input[data-flowcue-upload-target="1"]',
                force: false,
              });
            } finally {
              try { inputEl.removeAttribute("data-flowcue-upload-target"); } catch (_) {}
            }
            if (!cdpRes || !cdpRes.ok) {
              const errTxt = String((cdpRes && (cdpRes.error || cdpRes.code)) || "chrome.debugger 注入失败");
              errors.push(`cdp_input#0: ${errTxt}`);
              if (cdpRes && (cdpRes.code === "DEBUGGER_OCCUPIED" || cdpRes.code === "DEBUGGER_UNSUPPORTED")) {
                debuggerUnavailable = true;
              }
            } else {
              // 先等 Chromium 原生 DOM.setFileInputFiles 触发的上传生效（最多 4s），绝不盲目二次 dispatchEvent！
              let acc = await waitForAttachmentAppear(4000, () => false);
              if (!acc.accepted) {
                // 仅在完全无网络请求、无 DOM 变化且 input.files 仍残留文件时，兜底补发 1 次 change
                try {
                  if (inputEl.files && inputEl.files.length > 0) {
                    inputEl.dispatchEvent(new Event("change", { bubbles: true }));
                    acc = await waitForAttachmentAppear(3500, () => ((inputEl.files && inputEl.files.length) || 0) === 0);
                  }
                } catch (_) {}
              }
              if (acc.accepted) {
                attached = true;
                usedChannel = "cdp_input#0";
                acceptedReason = acc.reason;
              }
            }
          }
        }

        // 通道 5：chrome.debugger 原生文件拖放（nativeFileDrag 直接拖到可见 #prompt-textarea / <form> 中心）
        if (!attached && !debuggerUnavailable && !markIfAlreadyAccepted()) {
          const composer = findVisibleComposer(document) || document.querySelector("form");
          if (composer && typeof composer.getBoundingClientRect === "function") {
            const rect = composer.getBoundingClientRect();
            const cx = rect.width > 0 ? Math.round(rect.left + rect.width / 2) : 640;
            const cy = rect.height > 0 ? Math.round(rect.top + rect.height / 2) : 420;
            triedChannels.push("cdp_native_drag");
            const dragRes = await sendToExtension("nativeFileDrag", {
              paths: cleanPaths,
              x: cx,
              y: cy,
              force: false,
            });
            if (!dragRes || !dragRes.ok) {
              errors.push(`cdp_native_drag: ${String((dragRes && (dragRes.error || dragRes.code)) || "原生拖放失败")}`);
            } else {
              const acc = await waitForAttachmentAppear(6000);
              if (acc.accepted) {
                attached = true;
                usedChannel = "cdp_native_drag";
                acceptedReason = acc.reason;
              }
            }
          }
        }
      };

      await tryChannelsFrom(false);

      // 严禁在未上传成功时静默放行纯文字发送（防止关键帧丢参考图穿帮）
      if (!attached) {
        checkFatalUploadState();
        const afterSnap = snapshotComposerAttachments(document);
        const inputSummaries = Array.from(document.querySelectorAll('input[type="file"]')).map((el, i) => ({
          i,
          inForm: !!(el.closest && el.closest("form")),
          formVis: !!(el.closest && el.closest("form") && isElementVisible(el.closest("form"))),
          multiple: !!el.multiple,
          accept: String(el.accept || ""),
          capture: !!(el.hasAttribute && el.hasAttribute("capture")),
          filesLen: (el.files && el.files.length) || 0,
        }));
        gWarn(`参考图上传失败，已拦截纯文字发送（防止穿帮）| channels=${triedChannels.join("/")} | errors=${errors.join("; ")} | inputs=${JSON.stringify(inputSummaries)} | snap=${JSON.stringify(afterSnap)} | net=${JSON.stringify(readUploadNet())}`);
        const detail = errors.length ? `（${errors.slice(-2).join("；")}）` : "";
        throw Object.assign(
          new Error(`参考图上传未生效（已尝试 ${triedChannels.join("/") || "无可用通道"}，输入框未出现附件预览），已拦截发送以防穿帮${detail}`),
          { anomaly: "upload_failed" }
        );
      }

      // 附件已被 ChatGPT 接管：等待所有灰色骨架格 & 上传网络请求全部落定后再填词发送（默认上限 180 秒，可在设置中调大）
      const maxWaitSec = Math.round(uploadTimeoutMs / 1000);
      let settledCleanly = false;
      let settleReason = "";
      let settleStartAt = Date.now();
      let ghostRescued = false;

      for (let settleAttempt = 0; settleAttempt < 2; settleAttempt++) {
        settleStartAt = Date.now();
        const settleDeadline = settleStartAt + uploadTimeoutMs;
        gLog(`参考图已通过 [${usedChannel}] 被 ChatGPT 接收（信号=${acceptedReason || "dom"}），等待 ${cleanPaths.length} 张图上传完成（最长等待 ${maxWaitSec} 秒）...`);
        let lastConcrete = 0;
        let stableSince = 0;
        let lastStatusReportAt = 0;
        let noDomEvidenceSince = 0;
        let triggeredGhostFallback = false;

        while (Date.now() < settleDeadline) {
          checkFatalUploadState();
          const curSnap = snapshotComposerAttachments(document);
          const hardSpinners = countHardUploadingSpinners(document);
          const totalSpinners = countUploadingSpinners(document);
          const softSpinners = Math.max(0, totalSpinners - hardSpinners);
          const curNet = readUploadNet();
          const st = evaluateUploadSettleState({
            expectedCount: cleanPaths.length,
            beforeSnap,
            curSnap,
            beforeNetCompleted: beforeState.netCompleted,
            curNet,
            hardSpinners,
            softSpinners,
            beforeFormHeight: beforeState.formHeight,
          });
          const curHeightExpanded = beforeState.formHeight > 0 && ((curSnap.formHeight || 0) - beforeState.formHeight) >= 44;

          if (st.ready) {
            noDomEvidenceSince = 0;
            if (st.immediate) {
              settledCleanly = true;
              settleReason = st.reason;
              await delay(450);
              break;
            }
            const metric = Math.max(st.concreteAdded, st.totalAdded, st.netCompletedDelta);
            if (metric !== lastConcrete) {
              lastConcrete = metric;
              stableSince = Date.now();
            } else if (stableSince && Date.now() - stableSince >= (st.stableWaitMs || 2500)) {
              settledCleanly = true;
              settleReason = st.reason;
              await delay(350);
              break;
            }
          } else {
            stableSince = 0;
            // 幽灵通道自救：若连续 12 秒内既无在途网络上传、又无任何缩略图/灰格/转圈/表单增高，
            // 说明原 dt_input 通道并未真正挂载进当前可见输入框！立即跳出干等并自动切 paste/drop/CDP 备用通道！
            const totallyEmptyDom = (
              st.totalAdded === 0 &&
              st.concreteAdded === 0 &&
              st.skelDelta === 0 &&
              hardSpinners === 0 &&
              softSpinners === 0 &&
              !curHeightExpanded &&
              (curNet.inFlightCount || 0) === 0
            );
            if (totallyEmptyDom) {
              if (!noDomEvidenceSince) noDomEvidenceSince = Date.now();
              if (!ghostRescued && usedChannel.startsWith("dt_input") && Date.now() - noDomEvidenceSince >= 12000) {
                ghostRescued = true;
                triggeredGhostFallback = true;
                gWarn(`⚠️ 通道 [${usedChannel}] 触发后 12s 内输入框仍为 0 附件，自动切换 paste/drop/CDP 备用通道重试上传...`);
                break;
              }
            } else {
              noDomEvidenceSince = 0;
            }
            if (onStatus && Date.now() - lastStatusReportAt >= 5000) {
              lastStatusReportAt = Date.now();
              const waitedSec = Math.max(1, Math.round((Date.now() - settleStartAt) / 1000));
              const readyCount = Math.min(cleanPaths.length, Math.max(st.concreteAdded, 0));
              try {
                onStatus(`等待参考图上传完成 (${readyCount}/${cleanPaths.length} 张就绪，已等 ${waitedSec}s / 上限 ${maxWaitSec}s)...`);
              } catch (_) {}
            }
          }
          await delay(350);
        }

        if (triggeredGhostFallback) {
          // 刷新网络基线，跳过失效的 dt_input，依次尝试 paste_composer -> dt_drop_form -> cdp_input -> cdp_native_drag
          const freshNet = readUploadNet();
          beforeState.netStarted = freshNet.startedCount;
          beforeState.netCompleted = freshNet.completedCount;
          attached = false;
          usedChannel = "";
          acceptedReason = "";
          await tryChannelsFrom(true);
          if (attached) continue;
        }
        break;
      }

      // 发送前最后复核：先检查是否已触发文件附件数量限制/配额上限，再确认附件已全部上传就绪
      checkFatalUploadState();
      const finalSnap = snapshotComposerAttachments(document);
      const finalAdded = addedAttachmentCount(beforeSnap, finalSnap);
      const finalConcrete = addedConcreteAttachmentCount(beforeSnap, finalSnap);
      const finalSkelDelta = Math.max(0, (finalSnap.skeletonTiles || 0) - (beforeSnap.skeletonTiles || 0));
      const finalHardSpinners = countHardUploadingSpinners(document);
      const finalNet = readUploadNet();
      const heightExpanded = beforeState.formHeight > 0 && (finalSnap.formHeight - beforeState.formHeight) >= 44;

      if (!settledCleanly && (finalHardSpinners > 0 || (finalNet.inFlightCount || 0) > 0 || finalSkelDelta > 0) && finalConcrete < cleanPaths.length) {
        gWarn(`⚠️ 参考图上传等待超过 ${maxWaitSec} 秒仍未全部传完（就绪 ${finalConcrete}/${cleanPaths.length}），已拦截发送`, {
          usedChannel,
          finalSnap,
          finalNet,
          maxWaitSec,
        });
        throw Object.assign(
          new Error(`参考图上传超时（等待已达 ${maxWaitSec} 秒上限，仅就绪 ${finalConcrete}/${cleanPaths.length} 张），已拦截发送以防缺图穿帮（可在「统一设置 -> GPT生图」调大上传等待上限）`),
          { anomaly: "upload_failed" }
        );
      }
      if (finalAdded <= 0 && !heightExpanded) {
        gWarn(`参考图附件未出现在输入框内（新增附件=0/${cleanPaths.length}），已拦截纯文字发送 | channel=${usedChannel} | snap=${JSON.stringify(finalSnap)} | net=${JSON.stringify(finalNet)}`);
        throw Object.assign(
          new Error(`参考图上传未在输入框生效（0/${cleanPaths.length} 张可见），已拦截纯文字发送以防穿帮`),
          { anomaly: "upload_failed" }
        );
      }
      if (finalConcrete >= Math.max(cleanPaths.length * 2, 6)) {
        gWarn(`⚠️ 检测到输入框异常重复挂载了 ${finalConcrete} 张附件（预期 ${cleanPaths.length} 张），拦截发送以防错乱`, {
          usedChannel,
          acceptedReason,
          triedChannels,
          finalSnap,
        });
        throw Object.assign(
          new Error(`参考图异常重复挂载（检测到 ${finalConcrete} 张，预期 ${cleanPaths.length} 张），已拦截发送并自动重试`),
          { anomaly: "upload_failed" }
        );
      }
      const elapsedSec = ((Date.now() - settleStartAt) / 1000).toFixed(1);
      gLog(`✅ 参考图上传就绪（通道=${usedChannel}，信号=${acceptedReason || "dom"}，判定=${settleReason || "timeout_ready"}，新增附件=${Math.max(finalConcrete, finalAdded)}/${cleanPaths.length}，耗时=${elapsedSec}s/${maxWaitSec}s）`);
      return true;
    }

    async function fillAndSendPrompt(promptText, toolOpts = null, opts = {}) {
      const text = String(promptText || "").trim();
      if (!text) throw new Error("提示词不能为空");

      const maxAttempts = Math.max(1, Number(opts.maxAttempts) || 4);
      const retryDelayMs = Math.max(500, Number(opts.retryDelayMs) || 3000);
      const sendBtnTimeoutMs = Math.max(3000, Number(opts.sendBtnTimeoutMs) || 15000);
      const confirmTimeoutMs = Math.max(2000, Number(opts.confirmTimeoutMs) || 8000);
      const onStatus = typeof opts.onStatus === "function" ? opts.onStatus : null;

      const readComposerText = (el) => {
        if (!el) return "";
        if (el.tagName === "TEXTAREA" || el.tagName === "INPUT") {
          return String(el.value || "").trim();
        }
        return String(el.innerText || el.textContent || "").trim();
      };

      const setComposerText = (el, val) => {
        if (!el) return false;
        const minExpect = Math.min(6, String(val || "").length);
        try { el.focus(); } catch (_) {}
        if (el.tagName === "TEXTAREA" || el.tagName === "INPUT") {
          const proto = el.tagName === "INPUT" ? window.HTMLInputElement?.prototype : window.HTMLTextAreaElement?.prototype;
          const setter = Object.getOwnPropertyDescriptor(proto || window.HTMLTextAreaElement.prototype, "value")?.set;
          if (setter) setter.call(el, val);
          else el.value = val;
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
          return readComposerText(el).length >= minExpect;
        }
        // contenteditable / ProseMirror：通道 1 — innerText + InputEvent
        try {
          el.innerText = val;
          try {
            el.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, inputType: "insertText", data: val }));
          } catch (_) {
            el.dispatchEvent(new Event("input", { bubbles: true }));
          }
        } catch (_) {}
        if (readComposerText(el).length >= minExpect) return true;

        // 通道 2 — Selection + execCommand('insertText')（兼容新版 ProseMirror 拦截直接修改 innerText）
        try {
          el.focus();
          if (typeof document.createRange === "function" && typeof window.getSelection === "function") {
            const range = document.createRange();
            range.selectNodeContents(el);
            const sel = window.getSelection();
            if (sel) {
              sel.removeAllRanges();
              sel.addRange(range);
            }
          }
          if (typeof document.execCommand === "function") {
            document.execCommand("insertText", false, val);
          }
          el.dispatchEvent(new Event("input", { bubbles: true }));
        } catch (_) {}
        if (readComposerText(el).length >= minExpect) return true;

        // 通道 3 — 模拟 ClipboardEvent('paste') 写入纯文本
        try {
          el.focus();
          const dt = new DataTransfer();
          dt.setData("text/plain", val);
          const pasteEvt = new ClipboardEvent("paste", {
            bubbles: true,
            cancelable: true,
            clipboardData: dt,
          });
          el.dispatchEvent(pasteEvt);
          if (readComposerText(el).length < minExpect) {
            el.textContent = val;
            el.dispatchEvent(new Event("input", { bubbles: true }));
          }
        } catch (_) {}
        return readComposerText(el).length >= minExpect;
      };

      const pickEnabledSendBtn = () => {
        const pool = [];
        const seen = new Set();
        for (const sel of SEND_BTN_SELS) {
          for (const b of Array.from(document.querySelectorAll(sel))) {
            if (seen.has(b)) continue;
            seen.add(b);
            if (!b.disabled && b.getAttribute("aria-disabled") !== "true") pool.push(b);
          }
        }
        if (!pool.length) return null;
        const score = (b) => (isElementVisible(b) ? 4 : 0) + (b.type === "submit" ? 2 : 0) + (b.closest("form") ? 1 : 0);
        pool.sort((a, b) => score(b) - score(a));
        return pool[0];
      };

      // 只在重试循环开始前采集一次 usersBefore，防止延迟上屏导致重复点击发送；
      // hasSubmittedOnce 严格锁死：在真正写入描述词并触发发送之前，绝不允许 checkSendConfirmed 提前放行！
      const usersBefore = queryTopLevelNodes(document, USER_TURN_SEL).length;
      let hasSubmittedOnce = false;
      let hadPromptBeforeSubmit = false;

      const checkSendConfirmed = (uBefore, composerEl) => {
        if (!hasSubmittedOnce) return false;
        const userCount = queryTopLevelNodes(document, USER_TURN_SEL).length;
        let stopVisible = false;
        for (const s of Array.from(document.querySelectorAll(STOP_BTN_SEL))) {
          if (isMainChatStopButton(s)) {
            stopVisible = true;
            break;
          }
        }
        let loading = false;
        for (const lb of Array.from(document.querySelectorAll(LOADING_SEL))) {
          if (isMainChatLoadingNode(lb)) {
            loading = true;
            break;
          }
        }
        const comp = (composerEl && composerEl.isConnected !== false ? composerEl : null) || findVisibleComposer(document);
        const composerEmpty = !!(comp && !readComposerText(comp));
        const confirmed = isSendConfirmed({
          userCount,
          usersBefore: uBefore,
          stopVisible,
          loading,
          composerEmpty,
          hasSubmitted: hasSubmittedOnce,
          hadPromptBeforeSubmit,
        });
        if (confirmed) {
          const how = userCount > uBefore ? "user_bubble" : (stopVisible ? "stop_button" : "loading_after_submit");
          gLog(`🚀 发送已确认（判定=${how}，用户气泡=${userCount}/${uBefore}）`);
        }
        return confirmed;
      };

      const waitAttachmentSpinners = async (maxMs) => {
        const deadline = Date.now() + maxMs;
        while (Date.now() < deadline) {
          if (isStopRequested) throw Object.assign(new Error("已停止"), { anomaly: "stopped" });
          if (isHumanCheck(document)) throw Object.assign(new Error("检测到人机验证"), { anomaly: "human_check", hardStop: true });
          const loginStSpin = detectChatGptLoginState(document);
          if (loginStSpin.loggedIn === false) {
            throw Object.assign(new Error(loginStSpin.reason || "ChatGPT 页面未登录"), {
              anomaly: "logged_out",
              hardStop: true,
              loggedIn: false,
              loginReason: loginStSpin.reason || "ChatGPT 页面未登录",
            });
          }
          const spinners = document.querySelectorAll('form [role="progressbar"], [data-composer-attachments] [aria-busy="true"]').length;
          if (spinners === 0) return;
          await delay(300);
        }
      };

      const assertNoFatalPageError = () => {
        if (isStopRequested) throw Object.assign(new Error("已停止"), { anomaly: "stopped" });
        if (isHumanCheck(document)) throw Object.assign(new Error("检测到人机验证"), { anomaly: "human_check" });
        const loginSt = detectChatGptLoginState(document);
        if (loginSt.loggedIn === false) {
          throw Object.assign(new Error(loginSt.reason || "ChatGPT 页面未登录"), {
            anomaly: "logged_out",
            hardStop: true,
            loggedIn: false,
            loginReason: loginSt.reason || "ChatGPT 页面未登录",
          });
        }
        const bodyTxt = getNonComposerAlertText(document);
        const explicitAlertTxt = getExplicitAlertBannerText(document);
        const alertTxt = [bodyTxt, explicitAlertTxt].filter(Boolean).join("\n");
        if (detectMessageTooLong(alertTxt)) {
          throw Object.assign(new Error("ChatGPT 提示消息过长，未发出"), { anomaly: "message_too_long" });
        }
        const quotaHit = matchQuotaAcrossSources({
          explicitAlertText: explicitAlertTxt,
          pageAlertText: bodyTxt,
        });
        if (quotaHit) {
          throw buildQuotaErrorObj("pre_send", quotaHit);
        }
      };

      const probeDisabledSendButtonQuota = async () => {
        const disBtn = findDisabledSendButton(document);
        if (!disBtn) return null;
        // 1) 先读取按钮属性/已展开的悬浮提示
        const checkText = () => {
          const tip = readSendButtonTooltipText(document, disBtn);
          const qHit = matchQuotaAcrossSources({ tooltipText: tip });
          if (!qHit) return null;
          if (qHit.reason === "quota_exceeded" && qHit.cooldownHours == null) {
            return Object.assign({}, qHit, {
              exhausted: true,
              cooldownHours: 24.0,
              cooldownUntilTs: Math.round(Date.now() / 1000) + 24 * 3600,
            });
          }
          return Object.assign({}, qHit, {
            exhausted: true,
            anomaly: qHit.reason,
          });
        };
        let found = checkText();
        if (found) return found;

        // 2) 主动触发鼠标悬停/聚焦（同时作用于按钮本身与其 Radix 包装父元素，解决禁用按钮吞事件导致「11:13 前还可生成 0 张图像」未弹出的问题）
        const targets = [disBtn, disBtn.parentElement, disBtn.parentElement && disBtn.parentElement.parentElement].filter(Boolean);
        const fire = (el, type) => {
          try {
            if (type.startsWith("pointer") && typeof PointerEvent === "function") {
              el.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, pointerType: "mouse" }));
            } else if (type.startsWith("mouse")) {
              el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true }));
            } else {
              el.dispatchEvent(new Event(type, { bubbles: true }));
            }
          } catch (_) {}
        };
        for (const el of targets) {
          fire(el, "pointerenter");
          fire(el, "pointerover");
          fire(el, "mouseover");
          fire(el, "mouseenter");
        }
        try { disBtn.focus?.(); } catch (_) {}
        await delay(150);
        found = checkText();
        if (!found) {
          await delay(220);
          found = checkText();
        }
        for (const el of targets) {
          fire(el, "pointerleave");
          fire(el, "mouseleave");
        }
        try { disBtn.blur?.(); } catch (_) {}
        return found;
      };

      const tryFallbackSubmit = (composerEl) => {
        try {
          const form = composerEl.closest && composerEl.closest("form");
          if (form && typeof form.requestSubmit === "function") {
            form.requestSubmit();
            return true;
          }
        } catch (_) {}
        try {
          composerEl.focus();
          composerEl.dispatchEvent(new KeyboardEvent("keydown", {
            key: "Enter",
            code: "Enter",
            keyCode: 13,
            which: 13,
            bubbles: true,
            cancelable: true,
          }));
          return true;
        } catch (_) {}
        return false;
      };

      let lastErr = null;

      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        assertNoFatalPageError();
        if (hasSubmittedOnce && checkSendConfirmed(usersBefore, null)) return true;

        try {
          await waitAttachmentSpinners(attempt === 1 ? 15000 : 8000);
          let composer = await waitForComposer(attempt === 1 ? 30000 : 15000);
          if (hasSubmittedOnce && checkSendConfirmed(usersBefore, composer)) return true;

          const minExpectLen = Math.min(8, text.length);
          const curCompLen = readComposerText(composer).length;
          if (attempt === 1 || curCompLen < minExpectLen) {
            setComposerText(composer, text);
            await delay(250);
            if (toolOpts) {
              await selectImageTools(toolOpts);
            }
            await delay(250);
            // 选完「创建图像 / 网页搜索」工具后，ChatGPT React 可能重挂或清空 ProseMirror，必须重新定位并回读确认描述词仍在输入框内！
            const freshComposer = findVisibleComposer(document) || composer;
            if (freshComposer) composer = freshComposer;
            if (readComposerText(composer).length < minExpectLen) {
              setComposerText(composer, text);
              await delay(220);
            }
          }

          const btnDeadline = Date.now() + sendBtnTimeoutMs;
          let sendBtn = pickEnabledSendBtn();
          if (!sendBtn) {
            // 若输入框已有提示词但发送按钮仍被禁用，快速探测是否为「11:13 前还可生成 0 张图像」配额锁定，避免白等 60 秒！
            await delay(500);
            sendBtn = pickEnabledSendBtn();
            if (!sendBtn) {
              const qProbe = await probeDisabledSendButtonQuota();
              if (qProbe && qProbe.exhausted) {
                throw buildQuotaErrorObj("send_tooltip", qProbe);
              }
            }
          }
          let lastNudgeAt = Date.now();
          while (!sendBtn && Date.now() < btnDeadline) {
            assertNoFatalPageError();
            if (hasSubmittedOnce && checkSendConfirmed(usersBefore, composer)) return true;
            if (Date.now() - lastNudgeAt >= 2500) {
              lastNudgeAt = Date.now();
              const qProbeLoop = await probeDisabledSendButtonQuota();
              if (qProbeLoop && qProbeLoop.exhausted) {
                throw buildQuotaErrorObj("send_tooltip", qProbeLoop);
              }
              try {
                const liveComp = findVisibleComposer(document) || composer;
                if (liveComp) composer = liveComp;
                if (readComposerText(composer).length < minExpectLen) {
                  setComposerText(composer, text);
                  if (toolOpts) await selectImageTools(toolOpts);
                } else {
                  composer.focus();
                  composer.dispatchEvent(new Event("input", { bubbles: true }));
                }
              } catch (_) {}
            }
            await delay(300);
            sendBtn = pickEnabledSendBtn();
          }

          // 点击发送前做最终回读校验：严禁在输入框为空的情况下仅凭已传参考图触发裸发！
          const finalComp = findVisibleComposer(document) || composer;
          if (finalComp) composer = finalComp;
          let filledLen = readComposerText(composer).length;
          if (filledLen < minExpectLen) {
            setComposerText(composer, text);
            await delay(200);
            filledLen = readComposerText(composer).length;
          }
          if (filledLen === 0) {
            lastErr = new Error("描述词未能写入 ChatGPT 输入框，已拦截空文本发送");
            gWarn(`⚠️ 第 ${attempt}/${maxAttempts} 次填词后输入框仍为空，拦截发送并准备重试...`);
            continue;
          }

          let triggered = false;
          let submitVia = "";
          hadPromptBeforeSubmit = true;
          if (sendBtn) {
            try { sendBtn.scrollIntoView?.({ block: "nearest" }); } catch (_) {}
            sendBtn.click();
            triggered = true;
            submitVia = "send_button";
          } else if (attempt >= 2) {
            triggered = tryFallbackSubmit(composer);
            if (triggered) submitVia = "fallback_submit";
          }

          if (triggered) {
            hasSubmittedOnce = true;
            gLog(`✍️ 描述词已填入（${filledLen} 字），已触发发送（第 ${attempt}/${maxAttempts} 次，方式=${submitVia}）...`);
            const sentDeadline = Date.now() + confirmTimeoutMs;
            let didHalfwayFallback = false;
            const halfTime = Date.now() + Math.floor(confirmTimeoutMs / 2);
            while (Date.now() < sentDeadline) {
              await delay(250);
              assertNoFatalPageError();
              if (checkSendConfirmed(usersBefore, composer)) return true;
              if (attempt >= 2 && !didHalfwayFallback && Date.now() >= halfTime) {
                didHalfwayFallback = true;
                const stillBtn = pickEnabledSendBtn();
                if (stillBtn && isElementVisible(stillBtn)) {
                  tryFallbackSubmit(composer);
                }
              }
            }
          }

          lastErr = new Error(sendBtn ? "点击发送后页面未响应（网络延迟）" : "发送按钮暂未就绪（网络加载中）");
        } catch (err) {
          if (!shouldRetrySendError(err)) throw err;
          lastErr = err;
        }

        assertNoFatalPageError();
        if (hasSubmittedOnce && checkSendConfirmed(usersBefore, null)) return true;

        if (attempt < maxAttempts) {
          const waitSec = Math.max(1, Math.round(retryDelayMs / 1000));
          const msg = `发送未确认，${waitSec} 秒后第 ${attempt + 1}/${maxAttempts} 次重试发送...`;
          gWarn(`${msg} (${(lastErr && lastErr.message) || "网络延迟"})`);
          if (onStatus) {
            try { onStatus(msg); } catch (_) {}
          }
          const backoffEnd = Date.now() + retryDelayMs;
          while (Date.now() < backoffEnd) {
            await delay(250);
            assertNoFatalPageError();
            if (hasSubmittedOnce && checkSendConfirmed(usersBefore, null)) return true;
          }
        }
      }

      assertNoFatalPageError();
      throw lastErr || new Error("发送重试多次后仍失败");
    }

    async function extractSingleImageDataUrl(img, attemptIdx = 0) {
      try { img.scrollIntoView?.({ block: "center" }); } catch (_) {}
      const src = String(img.currentSrc || img.src || "").trim();
      if (!src) return null;

      if (!img.complete || Number(img.naturalWidth || 0) === 0) {
        await delay(400 + attemptIdx * 200);
      }
      const width = Number(img.naturalWidth || img.width || 0);
      const height = Number(img.naturalHeight || img.height || 0);
      const failReasons = [];

      if (src.startsWith("data:image/")) {
        return { data_url: src, ext: "png", width, height, src, channel: "inline_data", size: src.length };
      }

      // 1) 优先页面 fetch（无损原图字节，兼容 blob: 与带 Cookie 鉴权图，按魔数识别真实图片格式，彻底兼容 application/octet-stream！）
      try {
        const ac = typeof AbortController === "function" ? new AbortController() : null;
        const fetchTimer = ac ? setTimeout(() => { try { ac.abort(); } catch (_) {} }, 90000) : null;
        let resp;
        try {
          resp = await fetch(src, { credentials: "include", signal: ac ? ac.signal : undefined });
        } finally {
          if (fetchTimer) clearTimeout(fetchTimer);
        }
        if (resp && resp.ok) {
          const acBody = typeof AbortController === "function" ? new AbortController() : null;
          const bodyTimer = acBody ? setTimeout(() => { try { acBody.abort(); } catch (_) {} }, 90000) : null;
          let buf;
          try {
            buf = await resp.arrayBuffer();
          } finally {
            if (bodyTimer) clearTimeout(bodyTimer);
          }
          const parsed = arrayBufferToImageDataUrl(buf, resp.headers.get("content-type") || "");
          if (parsed && parsed.dataUrl) {
            return {
              data_url: parsed.dataUrl,
              ext: parsed.ext || "png",
              width,
              height,
              src,
              channel: "page_fetch",
              size: parsed.size || 0,
            };
          }
          failReasons.push(`page_fetch非有效图片(type=${resp.headers.get("content-type") || "unknown"},bytes=${buf ? buf.byteLength : 0})`);
        } else {
          failReasons.push(`page_fetch HTTP ${resp ? resp.status : "null"}`);
        }
      } catch (e) {
        failReasons.push(`page_fetch:${e && e.name === "AbortError" ? "超时90s" : String(e?.message || e)}`);
      }

      // 2) 后台 Service Worker 跨域抓取保底（120s 慢网宽限 + 魔数识别，支持 oaiusercontent / oaistatic / openai / azure blob）
      if (src.startsWith("https://")) {
        try {
          const bgRes = await sendToExtension("fetchImageDataUrl", { url: src });
          if (bgRes && bgRes.ok && bgRes.dataUrl && bgRes.dataUrl.length > 100) {
            return {
              data_url: bgRes.dataUrl,
              ext: "png",
              width,
              height,
              src,
              channel: "bg_fetch",
              size: Number(bgRes.size || 0),
            };
          }
          failReasons.push(`bg_fetch:${String((bgRes && bgRes.error) || "返回空")}`);
        } catch (e) {
          failReasons.push(`bg_fetch:${String(e?.message || e)}`);
        }
      }

      // 3) 最后兜底 Canvas 导出
      try {
        if (img.complete && width > 0 && height > 0) {
          const canvas = document.createElement("canvas");
          canvas.width = width;
          canvas.height = height;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(img, 0, 0);
          const dataUrl = canvas.toDataURL("image/png");
          if (dataUrl && dataUrl.startsWith("data:image/") && dataUrl.length > 100) {
            return { data_url: dataUrl, ext: "png", width, height, src, channel: "canvas", size: Math.round(dataUrl.length * 0.75) };
          }
        }
      } catch (e) {
        failReasons.push(`canvas:${String(e?.message || e)}`);
      }

      gWarn(`⚠️ 成图提取失败 (尝试 #${attemptIdx + 1}): ${failReasons.join(" | ")}`, { src: src.slice(0, 120), width, height });
      return null;
    }

    async function extractAllImagesBase64(imgEls, opts = {}) {
      const onStatus = opts && typeof opts.onStatus === "function" ? opts.onStatus : null;
      const out = [];
      const seen = new Set();
      const total = Array.isArray(imgEls) ? imgEls.length : 0;
      let idx = 0;
      for (const img of imgEls || []) {
        idx += 1;
        const src = String(img?.currentSrc || img?.src || "").trim();
        if (!src || seen.has(src)) continue;
        seen.add(src);
        let item = null;
        for (let retry = 0; retry < 3; retry++) {
          if (onStatus) {
            try {
              onStatus(retry === 0
                ? `正在下载提取成图 (${idx}/${total})...`
                : `正在重试提取成图 (${idx}/${total}，第 ${retry + 1}/3 次)...`);
            } catch (_) {}
          }
          item = await extractSingleImageDataUrl(img, retry);
          if (item && item.data_url) break;
          if (retry < 2) await delay(1500);
        }
        if (item && item.data_url) out.push(item);
      }
      return out;
    }

    async function waitForGeneratedImages(taskStartUserCount, opts = {}) {
      const timeoutMs = Number(opts.timeoutMs) || 300000;
      const imageLoadGraceMs = resolveImageLoadGraceMs(opts && opts.imageLoadGraceMs);
      const minWidth = Number(opts.minWidth) || 128;
      const autoNudge = opts.autoNudge !== false;
      const toolOpts = opts.toolOpts || null;
      const onProgress = typeof opts.onProgress === "function" ? opts.onProgress : null;
      const excludeImgKeys = opts.excludeImgKeys instanceof Set ? opts.excludeImgKeys : null;
      const expectedPromptText = String(opts.expectedPromptText || "").trim();
      const inspectOpts = { excludeImgKeys, expectedPromptText };
      const deadline = Date.now() + timeoutMs;

      let curTurnUserBase = taskStartUserCount;
      let sendAt = Date.now();
      let nudged = false;
      let sendRescued = false;
      let stableHits = 0;
      let lastImgSig = "";
      let lastReplyText = "";
      let idleSince = 0;
      let busyImgSince = 0;
      let lastProgressAt = 0;
      let lastWakeScrollAt = 0;
      let refusalConfirmHits = 0;
      let quotaConfirmHits = 0;
      let loggedIgnoredQuotaKey = "";
      let mismatchHits = 0;

      const wakeLazyImagesInTurn = () => {
        try {
          const turns = queryTopLevelNodes(document, ASSISTANT_TURN_SEL);
          const lastTurn = turns.length ? turns[turns.length - 1] : null;
          if (lastTurn) {
            const imgs = Array.from(lastTurn.querySelectorAll ? lastTurn.querySelectorAll("img") : []);
            for (const im of imgs) {
              try {
                if (im.getAttribute?.("loading") === "lazy") im.setAttribute("loading", "eager");
                im.scrollIntoView?.({ block: "center" });
              } catch (_) {}
            }
            if (!imgs.length) {
              try { lastTurn.scrollIntoView?.({ block: "center" }); } catch (_) {}
            }
          }
          const galImgs = Array.from(document.querySelectorAll(
            '[data-testid="generated-image-gallery"] img, [data-testid="generated-image-preview"] img'
          ));
          if (galImgs.length) {
            const lastGalImg = galImgs[galImgs.length - 1];
            try {
              if (lastGalImg.getAttribute?.("loading") === "lazy") lastGalImg.setAttribute("loading", "eager");
              lastGalImg.scrollIntoView?.({ block: "center" });
            } catch (_) {}
          }
        } catch (_) {}
      };

      while (Date.now() < deadline) {
        if (isStopRequested) return { ok: false, reason: "stopped", error: "任务已手动停止" };
        if (isHumanCheck(document)) {
          return { ok: false, anomaly: true, hardStop: true, reason: "human_check", error: "检测到人机验证，请手动处理" };
        }
        const loginStGen = detectChatGptLoginState(document);
        if (loginStGen.loggedIn === false) {
          return {
            ok: false,
            anomaly: true,
            hardStop: true,
            reason: "logged_out",
            error: loginStGen.reason || "ChatGPT 页面未登录",
            loggedIn: false,
            loginReason: loginStGen.reason || "ChatGPT 页面未登录",
          };
        }

        const now = Date.now();
        if (onProgress && now - lastProgressAt >= 5000) {
          lastProgressAt = now;
          const waitedSec = Math.max(1, Math.round((now - sendAt) / 1000));
          onProgress(`等待 ChatGPT 出图... 已等待 ${waitedSec}s`);
        }

        // 传入 taskStartUserCount 作为 imageAnchorUserCount + excludeImgKeys + expectedPromptText，严格锁定只收本任务新图！
        const turn = inspectTurnState(document, curTurnUserBase, minWidth, taskStartUserCount, inspectOpts);
        if (turn.promptMismatch) {
          mismatchHits += 1;
          if (mismatchHits >= 3) {
            gWarn("检测到页面用户气泡内容与当前任务提示词不匹配，立即中止收图以防跨任务串图");
            return {
              ok: false,
              anomaly: true,
              hardStop: true,
              reason: "prompt_mismatch",
              error: "页面对话内容与当前任务提示词不匹配，已拦截收图以防串图",
            };
          }
          await delay(1200);
          continue;
        }
        mismatchHits = 0;

        // 配额/上传类提示可来自 AI 回复或页面非输入框告警；内容防护拒画仅检查 AI 正式回复 + 显式错误 Toast，
        // 且绝不在正在生图/思考(busy)或已出图时误杀！
        const alertText = getNonComposerAlertText(document);
        const explicitAlertText = getExplicitAlertBannerText(document);
        const checkText = [turn.replyText, alertText, explicitAlertText].filter(Boolean).join("\n");
        const refuseCandidateText = [turn.replyText, explicitAlertText].filter(Boolean).join("\n");

        const qDec = evaluateQuotaDecision(
          turn,
          { explicitAlertText, pageAlertText: alertText, replyText: turn.replyText },
          { consecutiveHits: quotaConfirmHits + 1 }
        );
        if (qDec.action === "halt") {
          const hit = qDec.hit;
          const res = {
            ok: false,
            anomaly: true,
            hardStop: true,
            reason: hit.reason,
            error: formatQuotaError("wait_result", hit),
          };
          if (hit.resetTime) res.resetTime = hit.resetTime;
          if (hit.cooldownHours != null) res.cooldownHours = hit.cooldownHours;
          if (hit.cooldownUntilTs != null) res.cooldownUntilTs = hit.cooldownUntilTs;
          return res;
        } else if (qDec.action === "confirm_wait") {
          quotaConfirmHits += 1;
        } else if (qDec.action === "ignore_has_image" || qDec.action === "ignore_busy") {
          quotaConfirmHits = 0;
          const key = `${qDec.action}|${qDec.hit.source}|${qDec.hit.rule}|${qDec.hit.snippet}`;
          if (key !== loggedIgnoredQuotaKey) {
            loggedIgnoredQuotaKey = key;
            gWarn(`🛡️ 检测到配额类文案但已忽略（状态=${qDec.action}，来源=${qDec.hit.source}，规则=${qDec.hit.rule}，命中=«${_clipQuotaSnippet(qDec.hit.snippet, 80)}»）`);
          }
        } else {
          quotaConfirmHits = 0;
        }
        const hasImageProgress = !!(turn.images.length > 0 || turn.hasPendingImg || turn.hasImageCard || turn.imageCreatedText);
        if (!hasImageProgress) {
          const upErr = detectUploadLimit(checkText);
          if (upErr) return { ok: false, anomaly: false, hardStop: false, reason: "upload_failed", error: upErr };
          if (detectMessageTooLong(alertText)) {
            return { ok: false, anomaly: false, hardStop: false, skipOnly: true, reason: "message_too_long", error: "ChatGPT 提示消息过长" };
          }
        }

        const imgSig = turn.images.map((im) => String(im.currentSrc || im.src || "")).join("|");
        const busy = !!(turn.loading || turn.stopVisible || turn.hasPendingImg || turn.generatingText);

        // 内容防护拒画判定：仅在未出图且已彻底停止生成后才触发（防止正在生图或思考提及“guardrail”等场景词时被中途掐断！）
        const refDec = evaluateRefusalDecision(turn, refuseCandidateText, {
          consecutiveHits: refusalConfirmHits + 1,
        });
        if (refDec.action === "refuse") {
          return { ok: false, anomaly: false, hardStop: false, skipOnly: true, reason: "content_refusal", error: refDec.refuseErr };
        } else if (refDec.action === "confirm_wait") {
          refusalConfirmHits += 1;
        } else {
          refusalConfirmHits = 0;
        }

        if (turn.images.length > 0) {
          if (imgSig === lastImgSig) {
            stableHits += 1;
            if (busy && !busyImgSince) busyImgSince = now;
          } else {
            stableHits = 1;
            busyImgSince = busy ? now : 0;
          }
          lastImgSig = imgSig;
          idleSince = 0;

          const decision = evaluateWaitDecision(turn, {
            stableHits,
            busyImgStableMs: busyImgSince ? now - busyImgSince : 0,
            busyImgSettleMs: 25000,
          });
          if (decision === "done") {
            return { ok: true, images: turn.images, nudged };
          }
        } else {
          lastImgSig = "";
          stableHits = 0;
          busyImgSince = 0;

          const curText = String(turn.replyText || "").trim();
          const hasCreatedSig = !!(turn.imageCreatedText || turn.hasImageCard);
          const textChanged = curText !== lastReplyText;
          if (textChanged) {
            lastReplyText = curText;
            idleSince = (curText || hasCreatedSig) ? now : 0;
          } else if (!busy && turn.assistantsCount > 0 && (curText || hasCreatedSig)) {
            if (!idleSince) idleSince = now;
          } else {
            idleSince = 0;
          }

          if ((turn.hasPendingImg || hasCreatedSig) && now - lastWakeScrollAt >= 4000) {
            lastWakeScrollAt = now;
            wakeLazyImagesInTurn();
          }

          const decision = evaluateWaitDecision(turn, {
            elapsedSinceSendMs: now - sendAt,
            idleMs: idleSince ? now - idleSince : 0,
            textChanged,
            minWaitBeforeNoImageMs: 20000,
            idleGraceWithActionBarMs: imageLoadGraceMs,
            idleGraceNoActionBarMs: Math.max(45000, imageLoadGraceMs),
          });

          // 防假等自救：发送超过 25s 页面仍无新用户气泡、无停止按钮、无加载态，且输入框仍残留附件/文本或亮着发送按钮 -> 立即补发一次，若仍不上屏立刻中止，绝不白等 5 分钟！
          if (decision === "wait_busy" && !turn.hasOwnUserBubble && now - sendAt >= 25000) {
            const compNow = findVisibleComposer(document);
            const compTxtNow = compNow
              ? String(compNow.tagName === "TEXTAREA" || compNow.tagName === "INPUT" ? (compNow.value || "") : (compNow.innerText || compNow.textContent || "")).trim()
              : "";
            const snapNow = snapshotComposerAttachments(document);
            const composerHasUnsentContent = Boolean(
              compTxtNow.length > 0 ||
              (snapNow.previewImgs || 0) > 0 ||
              (snapNow.bgThumbs || 0) > 0 ||
              (snapNow.removeBtns || 0) > 0 ||
              (snapNow.chips || 0) > 0
            );
            let sendBtnVisible = false;
            for (const sel of SEND_BTN_SELS) {
              const sb = document.querySelector(sel);
              if (sb && isElementVisible(sb) && !sb.disabled && sb.getAttribute?.("aria-disabled") !== "true") {
                sendBtnVisible = true;
                break;
              }
            }
            if (shouldBailUnconfirmedSend(turn, {
              elapsedSinceSendMs: now - sendAt,
              composerHasUnsentContent,
              sendBtnVisible,
              minBailWaitMs: 25000,
            })) {
              if (!sendRescued && expectedPromptText) {
                sendRescued = true;
                gWarn("⚠️ 发送后 25 秒仍未检测到消息上屏且输入框仍有未发出内容，自动补填描述词并重发一次...");
                if (onProgress) {
                  try { onProgress("检测到消息未上屏，正在自动补填描述词并重发..."); } catch (_) {}
                }
                try {
                  await fillAndSendPrompt(expectedPromptText, toolOpts, { maxAttempts: 2, retryDelayMs: 2000 });
                  sendAt = Date.now();
                  await delay(1000);
                  continue;
                } catch (rescueErr) {
                  return {
                    ok: false,
                    anomaly: false,
                    reason: String((rescueErr && rescueErr.anomaly) || "send_not_confirmed"),
                    error: `消息未上屏，自动补发失败: ${(rescueErr && rescueErr.message) || rescueErr}`,
                  };
                }
              }
              gWarn("⚠️ 发送后页面仍无新对话气泡且内容滞留在输入框，提前结束无效等待");
              return {
                ok: false,
                anomaly: false,
                reason: "send_not_confirmed",
                error: "发送后 25 秒仍未检测到消息上屏（输入框内容未发出），已提前中止等待",
              };
            }
          }

          if (decision === "wait_image_load" && onProgress && now - lastProgressAt >= 4500) {
            lastProgressAt = now;
            const waitedSec = Math.max(1, Math.round((now - sendAt) / 1000));
            onProgress(`检测到成图已生成，等待高清图片加载完成... 已等待 ${waitedSec}s`);
          }

          if (decision === "image_load_timeout") {
            wakeLazyImagesInTurn();
            await delay(800);
            const recheckLoad = inspectTurnState(document, curTurnUserBase, minWidth, taskStartUserCount, inspectOpts);
            if (recheckLoad.images.length > 0 && !recheckLoad.promptMismatch) {
              return { ok: true, images: recheckLoad.images, nudged };
            }
            const waitLimSec = Math.round(Math.max(imageLoadGraceMs * 2, 90000) / 1000);
            let diagSummary = "";
            try {
              const rawImgs = Array.from(document.querySelectorAll(
                '[data-testid="generated-image-gallery"] img, [data-testid="generated-image-preview"] img, img[alt^="已生成图"], img[alt^="Generated image"], main img'
              ));
              const brief = rawImgs.slice(-4).map((im) => {
                const rr = typeof im.getBoundingClientRect === "function" ? im.getBoundingClientRect() : null;
                const sp = String(im.currentSrc || im.src || "").split("?")[0].slice(0, 60);
                return `${Math.round(rr?.width || 0)}x${Math.round(rr?.height || 0)}(nat:${im.naturalWidth || 0}x${im.naturalHeight || 0},c:${im.complete ? 1 : 0},tid:${im.closest?.('[data-testid]')?.getAttribute('data-testid') || '-'},src:${sp})`;
              });
              diagSummary = ` [候选img=${rawImgs.length}: ${brief.join(" | ")}]`;
            } catch (_) {}
            gWarn(`检测到页面已生成图片，但慢网加载等待超过 ${waitLimSec}s 仍未完成，避免误触发仅文字补发${diagSummary}`);
            return {
              ok: false,
              anomaly: false,
              reason: "image_load_timeout",
              error: `检测到图片已生成，但慢网加载等待超过 ${waitLimSec} 秒仍未显示完成（已跳过重复补发；可在设置中调大「成图加载等待」）`,
            };
          }

          if (decision === "no_image") {
            // 最终二次复核（同时滚动唤醒懒加载图）以防最后瞬间渲染完成或页面已有成图信号
            wakeLazyImagesInTurn();
            await delay(800);
            const recheck = inspectTurnState(document, curTurnUserBase, minWidth, taskStartUserCount, inspectOpts);
            if (recheck.images.length > 0 && !recheck.promptMismatch) {
              return { ok: true, images: recheck.images, nudged };
            }
            if (recheck.hasPendingImg || recheck.imageCreatedText || recheck.hasImageCard || recheck.loading || recheck.stopVisible) {
              await delay(1200);
              continue;
            }
            if (autoNudge && !nudged) {
              gWarn(`ChatGPT 仅回复了文字且等待 ${Math.round(imageLoadGraceMs / 1000)}s 仍未出图，自动补发一次生成指令...`);
              nudged = true;
              idleSince = 0;
              lastReplyText = "";
              curTurnUserBase = recheck.userCount;
              sendAt = Date.now();
              try {
                await fillAndSendPrompt("请不要只回复文字，请直接生成上述图片。", toolOpts);
                await delay(1500);
                continue;
              } catch (nudgeErr) {
                return { ok: false, anomaly: false, reason: "text_only_nudge_failed", error: `仅回复文字，补发失败: ${nudgeErr.message}` };
              }
            }
            return { ok: false, anomaly: false, reason: "text_only", error: "ChatGPT 仅回复文字未生成图片" };
          }
        }

        await delay(1200);
      }

      // 超时前再看一眼页面，已出图则直接收图（同样严格遵守防串图锚点与排除集）
      const finalTurn = inspectTurnState(document, curTurnUserBase, minWidth, taskStartUserCount, inspectOpts);
      if (finalTurn.images.length > 0 && !finalTurn.promptMismatch) {
        return { ok: true, images: finalTurn.images, nudged };
      }
      return { ok: false, anomaly: false, reason: "timeout", error: "等待 ChatGPT 出图超时" };
    }

    // ── 2.5 WebSocket 桌面端托管桥接 ──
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
    const TITLE_BADGE_RE = /^\[FC-[0-9A-Z]{4,8}[^\]]*\]\s*/;
    const CLOSE_MARK_RE = /^\[FLOWCLOSE-[^\]]*\]\s*/;
    const FC_PID_KEY = "__flowcue_launch_pid";

    function captureLaunchProfileId() {
      let pid = "";
      try {
        const rawHash = String(location.hash || "");
        if (rawHash.includes("fc_pid=")) {
          const kept = [];
          for (const part of rawHash.slice(1).split("&")) {
            const m = /^fc_pid=([A-Za-z0-9_-]{1,64})$/.exec(part);
            if (m) {
              if (!pid) pid = m[1];
              continue;
            }
            if (part) kept.push(part);
          }
          if (pid) {
            try { sessionStorage.setItem(FC_PID_KEY, pid); } catch (_) {}
            try {
              const newHash = kept.length ? ("#" + kept.join("&")) : "";
              history.replaceState(history.state, "", location.pathname + location.search + newHash);
            } catch (_) {}
          }
        }
      } catch (_) {}
      if (!pid) {
        try { pid = String(sessionStorage.getItem(FC_PID_KEY) || "").trim(); } catch (_) {}
      }
      return pid;
    }
    const launchProfileId = captureLaunchProfileId();

    function cleanCurrentUrl() {
      const raw = String((typeof location !== "undefined" && location.href) || "");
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

    let endpointIdx = 0;
    let socket = null;
    let reconnectTimer = null;
    let handshakeVerified = false;
    let serverSupportsResultAck = false;
    let useNativeFallback = false;
    let identity = { instance_id: "", instance_name: "", browser_session: "" };
    let extVersion = "";
    let bgVersion = "";
    let lastReportedUrl = "";
    let lastReportedReady = null;
    let lastReportedLoggedIn = undefined;

    function applyTitleBadge(locatePrefix = false) {
      if (!wsConnected || !identity.instance_id) return;
      try {
        const cur = String(document.title || "");
        if (CLOSE_MARK_RE.test(cur)) return;
        const rest = cur.replace(/^📍+\s*/, "").replace(TITLE_BADGE_RE, "");
        const badge = `[${identity.instance_id}${identity.instance_name ? " " + identity.instance_name : ""}] `;
        const want = (locatePrefix ? "📍 " : "") + badge + rest;
        if (cur !== want) document.title = want;
      } catch (_) {}
    }

    class RelayWebSocket {
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this._id = "gptws_" + Math.random().toString(36).slice(2, 9);
        this._closed = false;
        this._acked = false;
        this._fireClose = (code, reason) => {
          if (this._closed) return;
          this._closed = true;
          this.readyState = 3;
          clearTimeout(this._ackTimer);
          clearTimeout(this._openTimer);
          window.removeEventListener("message", this._onMsg);
          try { this.onclose?.({ code: code || 1006, reason: reason || "" }); } catch (_) {}
        };
        this._onMsg = (event) => {
          if (event.source !== window || !event.data || event.data.sender !== "flow-isolated-ws" || event.data.id !== this._id) return;
          const d = event.data;
          this._acked = true;
          clearTimeout(this._ackTimer);
          if (d.event === "ack") return;
          if (d.event === "open") {
            clearTimeout(this._openTimer);
            this.readyState = 1;
            try { this.onopen?.({}); } catch (_) {}
          } else if (d.event === "message") {
            try { this.onmessage?.({ data: d.data }); } catch (_) {}
          } else if (d.event === "error") {
            try { this.onerror?.({}); } catch (_) {}
          } else if (d.event === "close") {
            this._fireClose(d.code, d.reason);
          }
        };
        window.addEventListener("message", this._onMsg);
        this._postOrigin = (typeof location !== "undefined" && location && location.origin && location.origin !== "null") ? location.origin : "*";
        window.postMessage({ sender: "flow-main-ws", id: this._id, op: "open", url }, this._postOrigin);
        this._ackTimer = setTimeout(() => { if (!this._acked) this._fireClose(1006, "relay-timeout"); }, 2000);
        this._openTimer = setTimeout(() => { if (this.readyState === 0) this._fireClose(1006, "open-timeout"); }, 12000);
      }
      send(data) {
        if (this.readyState !== 1) return;
        window.postMessage({ sender: "flow-main-ws", id: this._id, op: "send", data: String(data) }, this._postOrigin);
      }
      close(code = 1000, reason = "") {
        if (this._closed) return;
        try { window.postMessage({ sender: "flow-main-ws", id: this._id, op: "close", code, reason }, this._postOrigin); } catch (_) {}
        this._fireClose(code, reason);
      }
    }

    function sendWs(obj) {
      if (!socket || socket.readyState !== 1) return false;
      try {
        socket.send(JSON.stringify(obj));
        return true;
      } catch (_) {
        return false;
      }
    }

    async function waitForWsOpen(maxWaitMs = 30000) {
      const deadline = Date.now() + maxWaitMs;
      while (Date.now() < deadline) {
        if (socket && socket.readyState === 1) return true;
        if (!socket || socket.readyState >= 2) {
          try { connectDesktopWs(); } catch (_) {}
        }
        await delay(300);
      }
      return !!(socket && socket.readyState === 1);
    }

    async function deliverGptTaskResult(resultPayload, opts = {}) {
      const maxAttempts = Math.max(1, Number(opts.maxAttempts) || 3);
      const ackTimeoutMs = Math.max(8000, Number(opts.ackTimeoutMs) || 25000);
      const onStatus = opts && typeof opts.onStatus === "function" ? opts.onStatus : null;
      let lastErr = "桌面端未确认接收成图";

      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        const wsReady = await waitForWsOpen(30000);
        if (!wsReady) {
          lastErr = "与 FlowCue 桌面端连接中断，等待重连 30s 超时";
          gWarn(`⚠️ 成图回传失败（第 ${attempt}/${maxAttempts} 次）：${lastErr}`);
          continue;
        }
        const reqId = "gptres_" + Math.random().toString(36).slice(2, 9) + "_" + Date.now().toString(36);
        const packet = Object.assign({}, resultPayload, { request_id: reqId });

        if (!serverSupportsResultAck) {
          const sent = sendWs(packet);
          if (sent) {
            return { ok: true, acked: false, savedCount: (packet.images || []).length, savedNames: [] };
          }
          lastErr = "WebSocket 发送成图数据失败";
          await delay(1200);
          continue;
        }

        if (onStatus && attempt > 1) {
          try { onStatus(`重传成图至桌面端落盘（第 ${attempt}/${maxAttempts} 次）...`); } catch (_) {}
        }

        const ackPromise = new Promise((resolve) => {
          let settled = false;
          const finish = (res) => {
            if (settled) return;
            settled = true;
            pendingResultAcks.delete(reqId);
            clearTimeout(timer);
            resolve(res);
          };
          const timer = setTimeout(() => finish({ _timeout: true }), ackTimeoutMs);
          pendingResultAcks.set(reqId, finish);
        });

        const sent = sendWs(packet);
        if (!sent) {
          const cancel = pendingResultAcks.get(reqId);
          if (cancel) cancel({ _sendFailed: true });
          lastErr = "WebSocket 发送成图数据包失败";
          gWarn(`⚠️ 成图回传发送失败（第 ${attempt}/${maxAttempts} 次），准备重试...`);
          await delay(1500);
          continue;
        }

        const ack = await ackPromise;
        if (ack && !ack._timeout && !ack._sendFailed) {
          const p = (ack.params && typeof ack.params === "object") ? ack.params : ack;
          if (p.ok) {
            return {
              ok: true,
              acked: true,
              savedCount: Number(p.saved_count || (packet.images || []).length),
              savedNames: Array.isArray(p.saved_names) ? p.saved_names : [],
              rescued: !!p.rescued,
            };
          }
          lastErr = String(p.error || "桌面端拒收或保存图片失败");
          if (p.retryable === false) {
            return { ok: false, acked: true, reason: String(p.reason || "desktop_save_rejected"), error: lastErr };
          }
          gWarn(`⚠️ 桌面端保存成图返回可重试失败（第 ${attempt}/${maxAttempts} 次）：${lastErr}`);
          await delay(1500);
          continue;
        }

        lastErr = ack && ack._timeout
          ? `等待 FlowCue 桌面端保存确认超时 (${Math.round(ackTimeoutMs / 1000)}s)`
          : "WebSocket 成图回传中断";
        gWarn(`⚠️ ${lastErr}（第 ${attempt}/${maxAttempts} 次），准备重试回传...`);
        await delay(1500);
      }

      return { ok: false, acked: false, reason: "result_delivery_failed", error: lastErr };
    }

    async function runGptBatch(batchId, tasks, settings = {}) {
      if (isRunning) {
        gWarn("当前已有正在运行的 GPT 批次，忽略重复派单");
        return;
      }
      isRunning = true;
      isStopRequested = false;
      currentBatchId = String(batchId || "");
      const useCreateImage = settings.create_image !== false && uiSettings.createImage;
      const useWebSearch = typeof settings.web_search === "boolean" ? settings.web_search : uiSettings.webSearch;
      const useAutoNudge = typeof settings.auto_nudge === "boolean" ? settings.auto_nudge : uiSettings.autoNudge;
      const maxConsecutiveFails = Math.max(1, Math.min(20, Number(settings.max_consecutive_fails) || 3));
      let consecutiveFails = Math.max(0, Number(settings.initial_consecutive_fails) || 0);

      let haltedByAnomaly = false;
      let anomalyInfo = null;
      let doneCount = 0;
      let failCount = 0;
      let skippedCount = 0;
      // 跨任务已收图 URL / 资产 ID 黑名单：同一浏览器内前一条任务收过的图绝对禁止被后一条任务再次收图！
      const sessionHarvestedImgKeys = new Set();

      const handleTaskFailure = (taskId, taskName, reasonCode, errMsg, explicitHardStop = false, extraMeta = null) => {
        const cleanReason = String(reasonCode || "task_failed").trim() || "task_failed";
        const cleanErr = String(errMsg || "生图失败");
        if (cleanReason === "stopped" || isStopRequested) {
          return true; // stop loop cleanly without marking anomaly
        }
        const decision = evaluateBatchFailureAction({
          reason: cleanReason,
          errorText: cleanErr,
          hardStop: !!explicitHardStop,
          consecutiveFails,
          maxConsecutiveFails,
        });
        consecutiveFails = decision.consecutiveFails;
        failCount += 1;
        if (decision.skipOnly) skippedCount += 1;

        const meta = extraMeta && typeof extraMeta === "object" ? extraMeta : {};
        const isNotLogged = (
          cleanReason === "logged_out" ||
          cleanReason === "not_logged_in" ||
          meta.loggedIn === false
        );
        const extraFields = {};
        if (isNotLogged) {
          extraFields.logged_in = false;
          extraFields.login_reason = String(meta.loginReason || cleanErr || "ChatGPT 页面未登录");
          extraFields.error_code = "NOT_LOGGED_IN";
        }
        if (meta.resetTime) extraFields.reset_time = String(meta.resetTime);
        if (Number.isFinite(Number(meta.cooldownHours)) && Number(meta.cooldownHours) > 0) {
          extraFields.cooldown_hours = Number(meta.cooldownHours);
        }
        if (Number.isFinite(Number(meta.cooldownUntilTs)) && Number(meta.cooldownUntilTs) > 0) {
          extraFields.cooldown_until = Number(meta.cooldownUntilTs);
        }

        sendWs({
          type: "gpt_task_status",
          platform: "chatgpt",
          batch_id: currentBatchId,
          task_id: taskId,
          status: "failed",
          reason: cleanReason,
          error: cleanErr,
          hard_stop: !!decision.hardStop,
          skip_only: !!decision.skipOnly,
          consecutive_fails: consecutiveFails,
          max_consecutive_fails: maxConsecutiveFails,
          ...extraFields,
        });

        if (decision.action === "halt_browser") {
          haltedByAnomaly = true;
          const finalReason = decision.anomalyReason || cleanReason;
          const finalMsg =
            finalReason === "consecutive_failures"
              ? `连续失败 ${consecutiveFails}/${maxConsecutiveFails} 次，自动停止该浏览器并切换（最近原因：${cleanErr}）`
              : cleanErr;
          anomalyInfo = {
            reason: finalReason,
            message: finalMsg,
            task_id: taskId,
            hard_stop: true,
            consecutive_fails: consecutiveFails,
            max_consecutive_fails: maxConsecutiveFails,
            ...extraFields,
          };
          sendWs({
            type: "gpt_account_anomaly",
            platform: "chatgpt",
            batch_id: currentBatchId,
            instance_id: identity.instance_id || "",
            email: tryExtractUserEmail(),
            reason: anomalyInfo.reason,
            message: anomalyInfo.message,
            task_id: taskId,
            hard_stop: true,
            consecutive_fails: consecutiveFails,
            max_consecutive_fails: maxConsecutiveFails,
            ...extraFields,
          });
          return true; // break out of batch
        }

        if (decision.action === "skip_next" || decision.skipOnly) {
          statusMessage = `⏭️ 跳过「${taskName}」（内容防护拒画），开启新对话继续下一条...`;
          updateUiStatus();
          gWarn(`[FlowCue-GPT] 任务「${taskName}」触发内容防护/拒画(${cleanReason})，已跳过本条任务，不计入连败、不终止浏览器，开启新对话继续下一条`);
          return false;
        }

        // 非额度/登录类单任务失败且未达连败上限：仅标注该任务失败，浏览器继续做下一条任务！
        statusMessage = `${taskName} 失败（连续 ${consecutiveFails}/${maxConsecutiveFails}），继续执行下一条...`;
        updateUiStatus();
        gWarn(`[FlowCue-GPT] 任务「${taskName}」失败(${cleanReason})，当前连续失败 ${consecutiveFails}/${maxConsecutiveFails}，不停止浏览器，继续后续任务`);
        return false; // keep running remaining tasks in this batch
      };

      setKeepAwake(true);
      updateUiStatus();

      try {
        // 批次启动前秒级预检：若当前 ChatGPT 页面未登录，立刻汇报 NOT_LOGGED_IN 并退出，避免白等 openNewChat
        const preLogin = detectChatGptLoginState(document);
        if (preLogin.loggedIn === false) {
          const firstTask = (tasks && tasks[0]) || {};
          const firstId = String(firstTask.task_id || firstTask.id || "gpt_1");
          const firstName = String(firstTask.name || firstId);
          const reasonMsg = preLogin.reason || "ChatGPT 页面未登录";
          gWarn(`批次启动前检测到未登录：${reasonMsg}，立即跳过本浏览器`);
          handleTaskFailure(firstId, firstName, "logged_out", reasonMsg, true, {
            loggedIn: false,
            loginReason: reasonMsg,
          });
        } else {
        for (let i = 0; i < (tasks || []).length; i++) {
          if (isStopRequested) break;
          const t = tasks[i] || {};
          const taskId = String(t.task_id || t.id || `gpt_${i + 1}`);
          const taskName = String(t.name || taskId);
          statusMessage = `正在执行 (${i + 1}/${tasks.length})：${taskName}`;
          updateUiStatus();
          sendWs({
            type: "gpt_task_status",
            platform: "chatgpt",
            batch_id: currentBatchId,
            task_id: taskId,
            status: "running",
            progress_text: `打开新聊天 (${i + 1}/${tasks.length})`,
          });

          try {
            if (i > 0) {
              await delay(1000);
              if (isStopRequested) break;
            }
            const curUrl = cleanCurrentUrl();
            await openNewChat({
              isFirstTask: i === 0,
              onStatus: (txt) => {
                statusMessage = `${taskName} · ${txt}`;
                updateUiStatus();
                sendWs({
                  type: "gpt_task_status",
                  platform: "chatgpt",
                  batch_id: currentBatchId,
                  task_id: taskId,
                  status: "running",
                  progress_text: txt,
                });
              },
            });
            const baselineUsers = queryTopLevelNodes(document, USER_TURN_SEL).length;
            const excludeImgKeys = new Set([
              ...collectPageGeneratedImageKeys(document, 64),
              ...sessionHarvestedImgKeys,
            ]);

            const uploadPaths = Array.isArray(t.upload_paths) ? t.upload_paths : [];
            if (uploadPaths.length > 0) {
              statusMessage = `正在上传 ${uploadPaths.length} 张参考图：${taskName}`;
              updateUiStatus();
              sendWs({
                type: "gpt_task_status",
                platform: "chatgpt",
                batch_id: currentBatchId,
                task_id: taskId,
                status: "running",
                progress_text: `上传参考图 (${uploadPaths.length} 张)`,
              });
              const uploadWaitMs = resolveUploadTimeoutMs(settings);
              await uploadLocalImages(uploadPaths, {
                uploadTimeoutMs: uploadWaitMs,
                onStatus: (txt) => {
                  statusMessage = `${taskName} · ${txt}`;
                  updateUiStatus();
                  sendWs({
                    type: "gpt_task_status",
                    platform: "chatgpt",
                    batch_id: currentBatchId,
                    task_id: taskId,
                    status: "running",
                    progress_text: txt,
                  });
                },
              });
            }

            const toolOpts = { createImage: useCreateImage, webSearch: useWebSearch };

            statusMessage = `发送描述词并等待生图：${taskName}`;
            updateUiStatus();
            const finalPrompt = String(t.final_prompt || t.prompt || "").trim();
            await fillAndSendPrompt(finalPrompt, toolOpts, {
              maxAttempts: 4,
              retryDelayMs: 3000,
              onStatus: (txt) => {
                statusMessage = `${taskName} · ${txt}`;
                updateUiStatus();
                sendWs({
                  type: "gpt_task_status",
                  platform: "chatgpt",
                  batch_id: currentBatchId,
                  task_id: taskId,
                  status: "running",
                  progress_text: txt,
                });
              },
            });

            // 发送后短等当前任务的用户气泡真正落入 DOM，防止在气泡未上屏空窗期内误判
            const bubbleWaitEnd = Date.now() + 6000;
            while (Date.now() < bubbleWaitEnd) {
              if (isStopRequested) break;
              if (queryTopLevelNodes(document, USER_TURN_SEL).length > baselineUsers) break;
              await delay(250);
            }

            sendWs({
              type: "gpt_task_status",
              platform: "chatgpt",
              batch_id: currentBatchId,
              task_id: taskId,
              status: "running",
              progress_text: "等待 ChatGPT 生成图片...",
            });

            const waitRes = await waitForGeneratedImages(baselineUsers, {
              timeoutMs: Number(settings.timeout_ms) || 300000,
              imageLoadGraceMs: resolveImageLoadGraceMs(settings),
              minWidth: 128,
              autoNudge: useAutoNudge,
              toolOpts,
              excludeImgKeys,
              expectedPromptText: finalPrompt,
              onProgress: (txt) => {
                statusMessage = `${taskName} · ${txt}`;
                updateUiStatus();
                sendWs({
                  type: "gpt_task_status",
                  platform: "chatgpt",
                  batch_id: currentBatchId,
                  task_id: taskId,
                  status: "running",
                  progress_text: txt,
                });
              },
            });

            if (!waitRes.ok) {
              const reasonCode = String(waitRes.reason || (waitRes.anomaly ? "anomaly" : "task_failed"));
              const errMsg = waitRes.error || "生图失败";
              const shouldBreak = handleTaskFailure(
                taskId,
                taskName,
                reasonCode,
                errMsg,
                !!waitRes.hardStop || !!waitRes.anomaly,
                {
                  loggedIn: waitRes.loggedIn,
                  loginReason: waitRes.loginReason,
                  resetTime: waitRes.resetTime,
                  cooldownHours: waitRes.cooldownHours,
                  cooldownUntilTs: waitRes.cooldownUntilTs,
                }
              );
              if (shouldBreak) break;
              continue;
            }

            gLog(`🖼️ 任务「${taskName}」检测到成图 ${waitRes.images.length} 张，开始提取原图字节...`);
            const imgs = await extractAllImagesBase64(waitRes.images, {
              onStatus: (txt) => {
                statusMessage = `${taskName} · ${txt}`;
                updateUiStatus();
                sendWs({
                  type: "gpt_task_status",
                  platform: "chatgpt",
                  batch_id: currentBatchId,
                  task_id: taskId,
                  status: "running",
                  progress_text: txt,
                });
              },
            });
            if (!imgs.length) {
              const shouldBreak = handleTaskFailure(
                taskId,
                taskName,
                "extract_failed",
                "检测到生成图片但图片数据提取失败（可查看控制台详细原因）",
                false
              );
              if (shouldBreak) break;
              continue;
            }

            const totalBytes = imgs.reduce((acc, im) => acc + Number(im.size || 0), 0);
            const channels = Array.from(new Set(imgs.map((im) => im.channel || "unknown"))).join(",");
            const mbStr = totalBytes > 0 ? `${(totalBytes / (1024 * 1024)).toFixed(2)}MB` : "已编码";
            gLog(`📦 任务「${taskName}」原图提取完成（${imgs.length} 张 · ${mbStr} · 通道=${channels}），正在发送至 FlowCue 桌面端保存...`);
            statusMessage = `正在保存成图到桌面端：${taskName}...`;
            updateUiStatus();

            const deliveryRes = await deliverGptTaskResult(
              {
                type: "gpt_task_result",
                platform: "chatgpt",
                batch_id: currentBatchId,
                task_id: taskId,
                task_name: taskName,
                project_name: String(t.project_name || ""),
                stage: String(t.stage || ""),
                slot_label: String(t.slot_label || ""),
                output_dir: String(t.output_dir || ""),
                images: imgs.map((im) => ({
                  data_url: im.data_url,
                  ext: im.ext || "png",
                  width: im.width || 0,
                  height: im.height || 0,
                })),
                nudged: !!waitRes.nudged,
                chat_url: cleanCurrentUrl() || curUrl,
              },
              {
                maxAttempts: 3,
                ackTimeoutMs: 25000,
                onStatus: (txt) => {
                  statusMessage = `${taskName} · ${txt}`;
                  updateUiStatus();
                },
              }
            );

            if (!deliveryRes.ok) {
              const shouldBreak = handleTaskFailure(
                taskId,
                taskName,
                deliveryRes.reason || "result_delivery_failed",
                deliveryRes.error || "成图发送至桌面端落盘失败",
                false
              );
              if (shouldBreak) break;
              continue;
            }

            for (const im of imgs) {
              for (const k of extractImageIdentityKeys(im.src || "")) {
                sessionHarvestedImgKeys.add(k);
              }
            }

            doneCount += 1;
            consecutiveFails = 0;
            const savedHint = (deliveryRes.savedNames && deliveryRes.savedNames.length)
              ? deliveryRes.savedNames.join(", ")
              : `${deliveryRes.savedCount || imgs.length} 张`;
            gLog(`✅ 任务「${taskName}」下载保存成功${deliveryRes.acked ? "（桌面端已落盘确认）" : "（已发送至桌面端）"}：${savedHint}`);
            statusMessage = `✅ 已下载保存：${taskName}（${savedHint}）`;
            updateUiStatus();
          } catch (taskErr) {
            const anomCode = String((taskErr && taskErr.anomaly) || "task_error");
            const errMsg = String((taskErr && taskErr.message) || taskErr || "未知错误");
            const shouldBreak = handleTaskFailure(
              taskId,
              taskName,
              anomCode,
              errMsg,
              !!(taskErr && taskErr.hardStop),
              taskErr && typeof taskErr === "object"
                ? {
                    loggedIn: taskErr.loggedIn,
                    loginReason: taskErr.loginReason,
                    resetTime: taskErr.resetTime,
                    cooldownHours: taskErr.cooldownHours,
                    cooldownUntilTs: taskErr.cooldownUntilTs,
                  }
                : null
            );
            if (shouldBreak) break;
            continue;
          }
        }
        }
      } finally {
        isRunning = false;
        setKeepAwake(false);
        statusMessage = haltedByAnomaly
          ? `账号异常中止：${anomalyInfo?.message || "请检查账号"}`
          : (isStopRequested
              ? `已停止（完成 ${doneCount}，失败 ${failCount}）`
              : `本批完成（成功 ${doneCount}，失败 ${failCount}）`);
        updateUiStatus();
        sendWs({
          type: "gpt_batch_finished",
          platform: "chatgpt",
          batch_id: currentBatchId,
          done_count: doneCount,
          fail_count: failCount,
          skipped_count: skippedCount,
          stopped: !!isStopRequested,
          halted_by_anomaly: haltedByAnomaly,
          anomaly: anomalyInfo,
        });
      }
    }

    async function handleWsMessage(raw) {
      let msg = null;
      try { msg = JSON.parse(raw); } catch (_) { return; }
      if (!msg || typeof msg !== "object") return;

      const action = msg.action || msg.type;
      const reqId = msg.request_id || "";
      if (action === "pong") return;

      if (action === "server_hello") {
        if (msg.caps && msg.caps.gpt_result_ack) {
          serverSupportsResultAck = true;
        }
        return;
      }

      if (action === "gpt_task_result_ack" && reqId) {
        const resolver = pendingResultAcks.get(reqId);
        if (resolver) {
          pendingResultAcks.delete(reqId);
          resolver(msg);
        }
        return;
      }

      if (action === "read_local_image_response" && reqId) {
        const resolver = pendingLocalImageReqs.get(reqId);
        if (resolver) {
          pendingLocalImageReqs.delete(reqId);
          resolver(msg);
        }
        return;
      }

      if (action === "get_current_url" || action === "get_points") {
        const u = cleanCurrentUrl();
        const loginSt = detectChatGptLoginState(document);
        sendWs({
          type: `${action}_response`,
          request_id: reqId,
          platform: "chatgpt",
          url: u,
          logged_in: loginSt.loggedIn,
          login_reason: loginSt.reason || "",
          email: tryExtractUserEmail(),
          instance_id: identity.instance_id,
          instance_name: identity.instance_name,
          data: { url: u, platform: "chatgpt", logged_in: loginSt.loggedIn, login_reason: loginSt.reason || "" },
        });
        return;
      }

      if (action === "locate_browser") {
        applyTitleBadge(true);
        sendToExtension("focusMyTab", { silent: !!(msg.params && msg.params.silent) }).catch(() => {});
        sendWs({ type: "locate_browser_response", request_id: reqId, success: true });
        return;
      }

      if (action === "close_browser") {
        sendWs({ type: "close_browser_response", request_id: reqId, success: true });
        setTimeout(() => { sendToExtension("closeBrowser", {}).catch(() => {}); }, 80);
        return;
      }

      if (action === "set_instance_name") {
        const nm = String((msg.params && msg.params.name) || "").trim();
        const r = await sendToExtension("setInstanceName", { name: nm });
        if (r && r.instance_name !== undefined) identity.instance_name = r.instance_name;
        if (idBadgeEl) idBadgeEl.textContent = identity.instance_id || "-";
        applyTitleBadge(false);
        return;
      }

      if (action === "reset_instance_id") {
        const r = await sendToExtension("resetInstanceId", {});
        if (r && r.instance_id) identity.instance_id = r.instance_id;
        if (idBadgeEl) idBadgeEl.textContent = identity.instance_id || "-";
        applyTitleBadge(false);
        return;
      }

      if (action === "stop_gpt_tasks") {
        isStopRequested = true;
        statusMessage = "桌面端已请求停止";
        updateUiStatus();
        return;
      }

      if (action === "execute_gpt_tasks") {
        runGptBatch(msg.batch_id, msg.tasks || [], msg.settings || {});
      }
    }

    let extContextDead = false;
    let reloadScheduled = false;
    const CTX_RELOAD_KEY = "__flowcue_gpt_ctx_reload_at";

    function handleExtensionContextInvalidated(reason = "") {
      if (!extContextDead) {
        extContextDead = true;
        useNativeFallback = true;
        gWarn(`检测到扩展上下文已失效 (${reason || "Extension context invalidated"})，切换直连并准备自动刷新恢复扩展桥梁`);
      }
      if (isRunning || reloadScheduled) return;
      try {
        const lastAt = Number(sessionStorage.getItem(CTX_RELOAD_KEY) || "0");
        if (Date.now() - lastAt < 30000) {
          return;
        }
        sessionStorage.setItem(CTX_RELOAD_KEY, String(Date.now()));
      } catch (_) {}
      reloadScheduled = true;
      statusMessage = "插件已更新，正在自动刷新恢复连接...";
      updateUiStatus();
      setTimeout(() => {
        if (!isRunning) {
          try { location.reload(); } catch (_) {}
        }
      }, 800);
    }

    window.addEventListener("message", (event) => {
      if (event.source !== window || !event.data || event.data.sender !== "flow-isolated-invalidated") return;
      handleExtensionContextInvalidated(event.data.reason || "flow-isolated-invalidated");
    });

    async function refreshExtensionMeta() {
      if (extContextDead) return;
      try {
        const info = await sendToExtension("getInstanceInfo", {});
        if (info && info.error && isExtensionContextInvalidatedMsg(info.error)) {
          handleExtensionContextInvalidated(info.error);
          return;
        }
        if (info && !info.error) {
          identity.instance_id = info.instance_id || identity.instance_id || "";
          identity.instance_name = info.instance_name || identity.instance_name || "";
          identity.browser_session = info.browser_session || identity.browser_session || "";
          if (idBadgeEl) idBadgeEl.textContent = identity.instance_id || "-";
        }
      } catch (_) {}
      if (extContextDead) return;
      try {
        const ver = await sendToExtension("getBgVersion", { checkDiskUpdate: !isRunning });
        if (ver && ver.error && isExtensionContextInvalidatedMsg(ver.error)) {
          handleExtensionContextInvalidated(ver.error);
          return;
        }
        if (ver && !ver.error) {
          bgVersion = ver.version || "";
          extVersion = ver.ext_version || GPT_SCRIPT_VERSION;
        }
      } catch (_) {}
    }

    const gptClientId = "gpt_ext_" + Math.random().toString(36).substring(2, 9);
    let connectingDesktopWs = false;
    async function connectDesktopWs() {
      if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
      if (connectingDesktopWs || (socket && (socket.readyState === 0 || socket.readyState === 1))) return;
      connectingDesktopWs = true;
      try {
        await refreshExtensionMeta();
      } finally {
        connectingDesktopWs = false;
      }
      if (reloadScheduled && !isRunning) return;
      if (socket && (socket.readyState === 0 || socket.readyState === 1)) return;
      const wsUrl = WS_ENDPOINTS[endpointIdx % WS_ENDPOINTS.length];
      let usedRelay = false;
      try {
        if (!useNativeFallback && !extContextDead) {
          socket = new RelayWebSocket(wsUrl);
          usedRelay = true;
        } else {
          socket = new WebSocket(wsUrl);
        }
      } catch (_) {
        scheduleReconnect(wsUrl, usedRelay);
        return;
      }

      const curSock = socket;
      curSock.onopen = () => {
        if (socket !== curSock) return;
        wsConnected = true;
        handshakeVerified = true;
        lastReportedUrl = cleanCurrentUrl();
        const readyNow = isPageReadyForChat(document);
        const loginNow = detectChatGptLoginState(document);
        lastReportedReady = readyNow;
        lastReportedLoggedIn = loginNow.loggedIn;
        if (!isRunning && loginNow.loggedIn === false) {
          statusMessage = `🔒 ChatGPT 未登录（已自动跳过并标注）`;
        }
        updateUiStatus();
        applyTitleBadge(false);
        sendWs({
          type: "online",
          client_id: gptClientId,
          platform: "chatgpt",
          url: lastReportedUrl,
          page_ready: readyNow,
          logged_in: loginNow.loggedIn,
          login_reason: loginNow.reason || "",
          email: tryExtractUserEmail(),
          instance_id: identity.instance_id,
          instance_name: identity.instance_name,
          browser_session: identity.browser_session,
          launch_profile_id: launchProfileId,
          ext_version: extVersion || GPT_SCRIPT_VERSION,
          bg_version: bgVersion,
        });
      };
      curSock.onmessage = (ev) => {
        if (ev && typeof ev.data === "string") handleWsMessage(ev.data);
      };
      curSock.onerror = () => {};
      curSock.onclose = (ev) => {
        if (socket === curSock) socket = null;
        wsConnected = false;
        updateUiStatus();
        const closeReason = String(ev?.reason || "");
        if (isExtensionContextInvalidatedMsg(closeReason)) {
          handleExtensionContextInvalidated(closeReason);
        }
        if (usedRelay && !handshakeVerified && shouldFallbackToNativeWs(closeReason)) {
          useNativeFallback = true;
        }
        if (!handshakeVerified) endpointIdx += 1;
        handshakeVerified = false;
        scheduleReconnect(wsUrl, usedRelay);
      };
    }

    function scheduleReconnect() {
      if (reconnectTimer) return;
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connectDesktopWs();
      }, 2500);
    }

    setInterval(() => {
      if (!wsConnected) return;
      const cur = cleanCurrentUrl();
      const readyNow = isPageReadyForChat(document);
      const loginNow = detectChatGptLoginState(document);
      if (
        (cur && cur !== lastReportedUrl) ||
        readyNow !== lastReportedReady ||
        loginNow.loggedIn !== lastReportedLoggedIn
      ) {
        if (cur) lastReportedUrl = cur;
        lastReportedReady = readyNow;
        lastReportedLoggedIn = loginNow.loggedIn;
        if (!isRunning) {
          if (loginNow.loggedIn === false) {
            statusMessage = `🔒 ChatGPT 未登录（已自动跳过并标注）`;
            updateUiStatus();
          } else if (loginNow.loggedIn === true && statusMessage.includes("未登录")) {
            statusMessage = "待命中 · 等待桌面端派发任务";
            updateUiStatus();
          }
        }
        sendWs({
          type: "url_updated",
          platform: "chatgpt",
          url: cur || lastReportedUrl,
          page_ready: readyNow,
          logged_in: loginNow.loggedIn,
          login_reason: loginNow.reason || "",
          instance_id: identity.instance_id,
          email: tryExtractUserEmail(),
        });
      }
      applyTitleBadge(false);
    }, 2500);

    connectDesktopWs();
  }

  return {
    GPT_SCRIPT_VERSION,
    DEFAULT_QUOTA_COOLDOWN_HOURS,
    DEFAULT_UPLOAD_TIMEOUT_MS,
    resolveUploadTimeoutMs,
    DEFAULT_IMAGE_LOAD_GRACE_MS,
    resolveImageLoadGraceMs,
    detectImageMimeFromBytes,
    arrayBufferToImageDataUrl,
    GENERATING_TEXT_RE,
    IMAGE_CREATED_TEXT_RE,
    STOP_BTN_SEL,
    LOADING_SEL,
    ACTION_BAR_SEL,
    isHumanCheck,
    isLoggedOut,
    detectChatGptLoginState,
    extractQuotaResetInfo,
    extractZeroImageQuotaInfo,
    extractUploadQuotaLimitInfo,
    findDisabledSendButton,
    readSendButtonTooltipText,
    detectQuotaExceededWithMatch,
    detectQuotaExceeded,
    matchQuotaAcrossSources,
    detectUploadQuotaExceeded,
    detectUploadLimit,
    detectContentRefusal,
    detectMessageTooLong,
    isSkipOnlyTaskReason,
    isHardAccountAnomaly,
    evaluateBatchFailureAction,
    findVisibleComposer,
    rankFileInputs,
    pickBestFileInput,
    dedupeUploadPaths,
    snapshotComposerAttachments,
    addedAttachmentCount,
    addedConcreteAttachmentCount,
    hasNewAttachment,
    detectUploadChannelAccepted,
    countHardUploadingSpinners,
    countUploadingSpinners,
    evaluateUploadSettleState,
    isLikelyGeneratedImg,
    queryTopLevelNodes,
    extractImageIdentityKeys,
    doesUserBubbleMatchPrompt,
    collectPageGeneratedImageKeys,
    isCleanNewChatState,
    inspectTurnState,
    evaluateRefusalDecision,
    evaluateQuotaDecision,
    evaluateWaitDecision,
    getNonComposerAlertText,
    getExplicitAlertBannerText,
    isMainChatLoadingNode,
    isMainChatStopButton,
    isSendConfirmed,
    shouldBailUnconfirmedSend,
    shouldRetrySendError,
    isExtensionContextInvalidatedMsg,
    shouldFallbackToNativeWs,
    isPageReadyForChat,
    bootBrowser,
  };
});
