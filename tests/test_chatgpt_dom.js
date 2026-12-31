const assert = require("assert");
const path = require("path");
const gpt = require(path.join(__dirname, "..", "extension", "injects", "chatgpt-ui.js"));

// 1. Version & Exports check
assert.strictEqual(typeof gpt.GPT_SCRIPT_VERSION, "string");
assert(gpt.GPT_SCRIPT_VERSION.length > 0);

// 2. Anomaly & Refusal text detectors
assert.ok(gpt.detectQuotaExceeded("您已达到生成图片的上限，请于 14:30 后再试"));
assert.ok(gpt.detectQuotaExceeded("Image generation limit resets in 3 hours"));
assert.strictEqual(gpt.detectQuotaExceeded("这是一段普通的图片描述回复"), "");

assert.ok(gpt.detectUploadLimit("上传未成功，请稍后再试"));
assert.ok(gpt.detectUploadLimit("Failed to upload file"));
assert.strictEqual(gpt.detectUploadLimit("上传完成"), "");

assert.ok(gpt.detectContentRefusal("非常抱歉，该请求违反我们的内容政策"));
assert.ok(gpt.detectContentRefusal("I can't generate that image because it violates our content policies"));
assert.strictEqual(gpt.detectContentRefusal("好的，图片已为你准备好"), "");

assert.strictEqual(gpt.detectMessageTooLong("消息过长，请精简"), true);
assert.strictEqual(gpt.detectMessageTooLong("The message is too long for this model"), true);
assert.strictEqual(gpt.detectMessageTooLong("正常长度"), false);

// 3. Minimal fake Document objects for DOM checks
function makeFakeDoc({ bodyText = "", selectors = {}, imgs = [], fileInputs = [] } = {}) {
  return {
    body: { innerText: bodyText, textContent: bodyText },
    querySelector(sel) {
      if (selectors[sel]) return selectors[sel][0] || null;
      return null;
    },
    querySelectorAll(sel) {
      if (sel.includes('input[type="file"]')) return fileInputs;
      for (const [k, v] of Object.entries(selectors)) {
        if (sel === k || sel.split(",").some((p) => k.includes(p.trim()))) return v;
      }
      return imgs;
    },
  };
}

// Human check detection (CF / Turnstile / verify text)
assert.strictEqual(gpt.isHumanCheck(makeFakeDoc({ bodyText: "Just a moment..." })), true);
assert.strictEqual(
  gpt.isHumanCheck({
    body: { innerText: "" },
    querySelector: (s) => (s.includes("cloudflare") ? { tagName: "IFRAME" } : null),
  }),
  true
);
assert.strictEqual(gpt.isHumanCheck(makeFakeDoc({ bodyText: "Welcome to ChatGPT" })), false);

// Logged out detection
assert.strictEqual(
  gpt.isLoggedOut({
    body: { innerText: "Log in or sign up" },
    querySelector: (s) => (s.includes("login-button") ? { tagName: "BUTTON" } : null),
    querySelectorAll: () => [],
  }),
  true
);

// pickBestFileInput: skips capture, prefers multiple + accept image
const picked = gpt.pickBestFileInput(
  makeFakeDoc({
    fileInputs: [
      { hasAttribute: (a) => a === "capture", multiple: true, accept: "image/*" },
      { hasAttribute: () => false, multiple: false, accept: "" },
      { hasAttribute: () => false, multiple: true, accept: "image/*" },
    ],
  })
);
assert.strictEqual(picked.multiple, true);
assert.strictEqual(picked.accept, "image/*");

// isLikelyGeneratedImg filters user attachments vs keeping 2+ generated variants
const refAttachment = {
  src: "https://oaiusercontent.com/ref.png",
  naturalWidth: 512,
  naturalHeight: 512,
  complete: true,
  closest: (s) => (s.includes("data-composer-attachments") ? {} : null),
};
const genImg1 = {
  src: "https://files.oaiusercontent.com/gen_1.png",
  alt: "Generated image",
  naturalWidth: 1024,
  naturalHeight: 1536,
  complete: true,
  closest: () => null,
};
const genImg2 = {
  src: "https://files.oaiusercontent.com/gen_2.png",
  alt: "已生成图像",
  naturalWidth: 1024,
  naturalHeight: 1536,
  complete: true,
  closest: () => null,
};
assert.strictEqual(gpt.isLikelyGeneratedImg(refAttachment, null, 128), false);
assert.strictEqual(gpt.isLikelyGeneratedImg(genImg1, null, 128), true);
assert.strictEqual(gpt.isLikelyGeneratedImg(genImg2, null, 128), true);

// 4. Expanded selectors, GENERATING_TEXT_RE, hasPendingImg, evaluateWaitDecision & imageAnchorUserCount
assert.strictEqual(gpt.GENERATING_TEXT_RE.test("正在创建图片..."), true);
assert.strictEqual(gpt.GENERATING_TEXT_RE.test("Creating image"), true);
assert.strictEqual(gpt.GENERATING_TEXT_RE.test("正在思考中"), true);
assert.strictEqual(gpt.GENERATING_TEXT_RE.test("已完成，这是一只白猫"), false);
assert.ok(gpt.STOP_BTN_SEL.includes("data-testid*=\"stop\""));
assert.ok(gpt.LOADING_SEL.includes("aria-busy=\"true\""));
assert.ok(gpt.ACTION_BAR_SEL.includes("copy-turn-action-button"));

// evaluateWaitDecision must NEVER declare no_image when <20s elapsed, or when busy, or when hasActionBar grace (<8s)
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 0, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, hasActionBar: false, images: [], replyText: "" },
    { elapsedSinceSendMs: 5000, idleMs: 4000 }
  ),
  "wait_busy"
);
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: true, hasActionBar: false, images: [], replyText: "正在创建图片" },
    { elapsedSinceSendMs: 45000, idleMs: 40000 }
  ),
  "wait_busy"
);
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: true, generatingText: false, hasActionBar: true, images: [], replyText: "好的" },
    { elapsedSinceSendMs: 30000, idleMs: 12000 }
  ),
  "wait_busy"
);
// Too early (<20s) even with action bar
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, hasActionBar: true, images: [], replyText: "这是一段纯文字" },
    { elapsedSinceSendMs: 14000, idleMs: 10000 }
  ),
  "wait_grace"
);
// No action bar -> needs 30s idle grace before text-only
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, hasActionBar: false, images: [], replyText: "只有文字" },
    { elapsedSinceSendMs: 25000, idleMs: 12000 }
  ),
  "wait_grace"
);
// v1.9.4: Default image-load grace with action bar is now 45s (prevents premature auto-nudge on slow networks!)
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, hasActionBar: true, images: [], replyText: "只有文字" },
    { elapsedSinceSendMs: 25000, idleMs: 9000 }
  ),
  "wait_grace"
);
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, hasActionBar: true, images: [], replyText: "只有文字" },
    { elapsedSinceSendMs: 60000, idleMs: 46000 }
  ),
  "no_image"
);
// Generated image stable after 2 checks or 25s busy settle
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, hasActionBar: true, images: [genImg1], replyText: "" },
    { stableHits: 2 }
  ),
  "done"
);
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: true, stopVisible: true, hasPendingImg: false, generatingText: false, hasActionBar: false, images: [genImg1], replyText: "" },
    { stableHits: 5, busyImgStableMs: 26000 }
  ),
  "done"
);

// inspectTurnState detects pending image and preserves Turn 1 image across Turn 2 nudge anchor
const u1 = { id: "u1" };
const u2 = { id: "u2" };
const imgInTurn1 = {
  src: "https://cdn.oaistatic.com/gen_turn1.png",
  alt: "Generated image",
  naturalWidth: 1024,
  naturalHeight: 1024,
  complete: true,
  closest: () => null,
};
const pendingImg = {
  src: "https://oaiusercontent.com/loading_img.png",
  alt: "Generated image",
  naturalWidth: 0,
  naturalHeight: 0,
  complete: false,
  closest: () => null,
};
const order = [u1, imgInTurn1, u2, pendingImg];
u1.compareDocumentPosition = (el) => (order.indexOf(el) > order.indexOf(u1) ? 4 : 2);
u2.compareDocumentPosition = (el) => (order.indexOf(el) > order.indexOf(u2) ? 4 : 2);
const fakeMultiTurnDoc = {
  body: { innerText: "" },
  querySelectorAll(sel) {
    if (sel.includes("generated-image-gallery")) return [imgInTurn1, pendingImg];
    if (sel.includes("user-message-bubble")) return [u1, u2];
    if (sel.includes("assistant")) return [];
    return [];
  },
};
const stateAnchored = gpt.inspectTurnState(fakeMultiTurnDoc, 1, 128, 0);
assert.strictEqual(stateAnchored.images.length, 1);
assert.strictEqual(stateAnchored.images[0], imgInTurn1);
assert.strictEqual(stateAnchored.hasPendingImg, true);

// 5. v1.6.1 standalone quota-exhausted detection (Chinese & English without explicit "image")
assert.ok(gpt.detectQuotaExceeded("抱歉，当前账号没有配额了，请明天再试"));
assert.ok(gpt.detectQuotaExceeded("配额已用完，无法继续生成"));
assert.ok(gpt.detectQuotaExceeded("You've reached your limit. No quota remaining."));
assert.strictEqual(gpt.detectQuotaExceeded("这是一段普通的画面构图回复"), "");

// 6. v1.6.2 send-confirmation & retry eligibility helpers
assert.strictEqual(gpt.isSendConfirmed({ userCount: 1, usersBefore: 0 }), true);
assert.strictEqual(gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: true }), true);
assert.strictEqual(gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: false, loading: true, composerEmpty: true }), true);
assert.strictEqual(gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: false, loading: true, composerEmpty: false }), false);
assert.strictEqual(gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: false, loading: false, composerEmpty: false }), false);

assert.strictEqual(gpt.shouldRetrySendError(new Error("发送按钮暂未就绪（网络加载中）")), true);
assert.strictEqual(gpt.shouldRetrySendError(new Error("点击发送后页面未响应（网络延迟）")), true);
assert.strictEqual(gpt.shouldRetrySendError(Object.assign(new Error("配额上限"), { anomaly: "quota_exceeded" })), false);
assert.strictEqual(gpt.shouldRetrySendError(Object.assign(new Error("人机"), { anomaly: "human_check" })), false);
assert.strictEqual(gpt.shouldRetrySendError(Object.assign(new Error("登出"), { anomaly: "logged_out" })), false);
assert.strictEqual(gpt.shouldRetrySendError(Object.assign(new Error("过长"), { anomaly: "message_too_long" })), false);
assert.strictEqual(gpt.shouldRetrySendError(Object.assign(new Error("已停止"), { anomaly: "stopped" })), false);

// 7. v1.6.3 page readiness gate (isPageReadyForChat)
function makeReadyDoc({ readyState = "complete", bodyText = "What can I help with?", composer = null, splash = null } = {}) {
  return {
    readyState,
    body: { innerText: bodyText },
    querySelector(sel) {
      if (sel.includes("prompt-textarea") || sel.includes("ProseMirror")) return composer;
      if (sel.includes("splash")) return splash;
      return null;
    },
    querySelectorAll(sel) {
      if ((sel.includes("prompt-textarea") || sel.includes("ProseMirror")) && composer) return [composer];
      return [];
    },
  };
}
const visibleComposer = {
  disabled: false,
  offsetParent: {},
  getAttribute: () => null,
  getBoundingClientRect: () => ({ width: 320, height: 48 }),
};
const hiddenComposer = {
  disabled: false,
  offsetParent: null,
  getAttribute: () => null,
  getBoundingClientRect: () => ({ width: 0, height: 0 }),
};
const disabledComposer = {
  disabled: true,
  offsetParent: {},
  getAttribute: () => "true",
  getBoundingClientRect: () => ({ width: 320, height: 48 }),
};
const visibleSplash = {
  offsetParent: {},
  getBoundingClientRect: () => ({ width: 400, height: 400 }),
};

assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ readyState: "loading", composer: visibleComposer })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ readyState: "interactive", composer: visibleComposer })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ bodyText: "Verify you are human", composer: visibleComposer })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ bodyText: "Log in or sign up", composer: null })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ composer: null })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ composer: hiddenComposer })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ composer: disabledComposer })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ splash: visibleSplash, composer: visibleComposer })), false);
assert.strictEqual(gpt.isPageReadyForChat(makeReadyDoc({ composer: visibleComposer })), true);

// 8. v1.6.4 composer-first file input ranking & strict attachment snapshot diffing
const composerInput = {
  multiple: true,
  accept: "",
  disabled: false,
  hasAttribute: () => false,
  closest: (sel) => (sel.includes("form") ? composerFormObj : (sel.includes("main") ? {} : null)),
};
const strayImageInput = {
  multiple: true,
  accept: "image/*",
  disabled: false,
  hasAttribute: () => false,
  closest: (sel) => (sel.includes("dialog") || sel.includes("nav") ? {} : null),
};
const composerFormObj = {
  contains: (el) => el === composerInput,
  querySelectorAll() { return []; },
};
const composerElObj = {
  closest: (sel) => (sel.includes("form") ? composerFormObj : null),
};
const rankDoc = {
  querySelector(sel) {
    if (sel.includes("prompt-textarea")) return composerElObj;
    if (sel === "form") return composerFormObj;
    return null;
  },
  querySelectorAll(sel) {
    if (sel.includes('input[type="file"]')) return [strayImageInput, composerInput];
    return [];
  },
};
const rankedInputs = gpt.rankFileInputs(rankDoc);
assert.strictEqual(rankedInputs[0], composerInput, "Composer <form> input must beat stray dialog/nav image/* input");
assert.strictEqual(gpt.pickBestFileInput(rankDoc), composerInput);

// Attachment snapshot: static avatar img in <form> must NOT trigger false positive; blob img / bg-image / remove button MUST register strictly > before
function makeAttachmentDoc({ formImgs = [], formBgEls = [], formBtns = [], chips = [], spinners = [] } = {}) {
  const formNode = {
    querySelectorAll(sel) {
      if (sel === "img") return formImgs;
      if (sel.includes("background") || sel.includes("blob:")) return formBgEls;
      if (sel === "button") return formBtns;
      return [];
    },
  };
  return {
    querySelector(sel) {
      if (sel.includes("prompt-textarea")) return { closest: (s) => (s.includes("form") ? formNode : null) };
      if (sel === "form") return formNode;
      return null;
    },
    querySelectorAll(sel) {
      if (sel.includes("data-composer-attachments") && sel.includes("file-tile")) return chips;
      if (sel.includes("progressbar") || sel.includes("animate-spin") || sel.includes("uploading") || sel.includes("aria-busy")) return spinners;
      return [];
    },
  };
}

const staticAvatar = { src: "https://cdn.example.com/static-icon.svg", alt: "User avatar", className: "avatar-img" };
const blobPreviewImg = { src: "blob:https://chatgpt.com/1234-5678", alt: "Uploaded image", className: "" };
const bgThumbDiv = { style: { backgroundImage: 'url("blob:https://chatgpt.com/abcd-ef01")' } };
const removeAttBtn = { getAttribute: (k) => (k === "aria-label" ? "移除附件" : null) };
const voiceBtn = { getAttribute: (k) => (k === "aria-label" ? "语音输入" : null) };

const snapBefore = gpt.snapshotComposerAttachments(makeAttachmentDoc({ formImgs: [staticAvatar], formBtns: [voiceBtn] }));
assert.deepStrictEqual(snapBefore, {
  previewImgs: 0,
  bgThumbs: 0,
  removeBtns: 0,
  chips: 0,
  skeletonTiles: 0,
  formHeight: 0,
  sendBtnReady: false,
});
assert.strictEqual(gpt.hasNewAttachment(snapBefore, snapBefore), false);

const snapAfterBlob = gpt.snapshotComposerAttachments(makeAttachmentDoc({ formImgs: [staticAvatar, blobPreviewImg], formBtns: [voiceBtn] }));
assert.strictEqual(gpt.hasNewAttachment(snapBefore, snapAfterBlob), true);
assert.strictEqual(gpt.addedAttachmentCount(snapBefore, snapAfterBlob), 1);

const snapAfterBg = gpt.snapshotComposerAttachments(makeAttachmentDoc({ formBgEls: [bgThumbDiv], formBtns: [voiceBtn, removeAttBtn] }));
assert.strictEqual(gpt.hasNewAttachment(snapBefore, snapAfterBg), true);
assert.strictEqual(gpt.addedAttachmentCount(snapBefore, snapAfterBg), 1);

const visibleSpinner = { hidden: false, getBoundingClientRect: () => ({ width: 20, height: 20 }) };
const hiddenSpinner = { hidden: true, getBoundingClientRect: () => ({ width: 0, height: 0 }) };
assert.strictEqual(gpt.countUploadingSpinners(makeAttachmentDoc({ spinners: [visibleSpinner, hiddenSpinner] })), 1);

// 9. v1.6.12 hard account anomaly vs task-level failure & consecutive failure threshold engine
assert.ok(gpt.detectUploadQuotaExceeded("您已达到上传上限，请稍后再试"));
assert.ok(gpt.detectUploadQuotaExceeded("You reached the file upload limit"));
assert.strictEqual(gpt.detectUploadQuotaExceeded("上传失败，请重试"), "");

assert.ok(gpt.detectContentRefusal("您上传的图片违反了我们的内容政策，无法处理这张图片"));
assert.ok(gpt.detectContentRefusal("This image doesn't follow our content policy and safety system blocked it."));

assert.strictEqual(gpt.isHardAccountAnomaly("quota_exceeded", ""), true);
assert.strictEqual(gpt.isHardAccountAnomaly("upload_quota_exceeded", ""), true);
assert.strictEqual(gpt.isHardAccountAnomaly("human_check", ""), true);
assert.strictEqual(gpt.isHardAccountAnomaly("logged_out", ""), true);
assert.strictEqual(gpt.isHardAccountAnomaly("task_error", "当前账号配额已用完"), true);
assert.strictEqual(gpt.isHardAccountAnomaly("content_refusal", "上传的图片违反了规则"), false);
assert.strictEqual(gpt.isHardAccountAnomaly("upload_failed", "上传失败"), false);
assert.strictEqual(gpt.isHardAccountAnomaly("timeout", "等待 ChatGPT 出图超时"), false);
assert.strictEqual(gpt.isHardAccountAnomaly("text_only", "ChatGPT 仅回复文字未生成图片"), false);

// Quota error -> halt browser immediately even on 1st failure
const dQuota = gpt.evaluateBatchFailureAction({
  reason: "quota_exceeded",
  errorText: "触发 ChatGPT 图像生成配额上限",
  hardStop: true,
  consecutiveFails: 0,
  maxConsecutiveFails: 3,
});
assert.strictEqual(dQuota.action, "halt_browser");
assert.strictEqual(dQuota.hardStop, true);
assert.strictEqual(dQuota.anomalyReason, "quota_exceeded");

// Runtime failures (upload_failed / timeout / text_only) -> continue next task for 1st & 2nd; halt on 3rd consecutive
const dRun1 = gpt.evaluateBatchFailureAction({
  reason: "upload_failed",
  errorText: "上传失败",
  consecutiveFails: 0,
  maxConsecutiveFails: 3,
});
assert.strictEqual(dRun1.action, "continue_next");
assert.strictEqual(dRun1.hardStop, false);
assert.strictEqual(dRun1.consecutiveFails, 1);

const dRun2 = gpt.evaluateBatchFailureAction({
  reason: "text_only",
  errorText: "ChatGPT 仅回复文字未生成图片",
  consecutiveFails: dRun1.consecutiveFails,
  maxConsecutiveFails: 3,
});
assert.strictEqual(dRun2.action, "continue_next");
assert.strictEqual(dRun2.hardStop, false);
assert.strictEqual(dRun2.consecutiveFails, 2);

const dRun3 = gpt.evaluateBatchFailureAction({
  reason: "timeout",
  errorText: "等待 ChatGPT 出图超时",
  consecutiveFails: dRun2.consecutiveFails,
  maxConsecutiveFails: 3,
});
assert.strictEqual(dRun3.action, "halt_browser");
assert.strictEqual(dRun3.hardStop, true);
assert.strictEqual(dRun3.anomalyReason, "consecutive_failures");
assert.strictEqual(dRun3.consecutiveFails, 3);

// Custom threshold = 5 -> 4th still continues, 5th halts
const dCustom4 = gpt.evaluateBatchFailureAction({
  reason: "upload_failed",
  consecutiveFails: 3,
  maxConsecutiveFails: 5,
});
assert.strictEqual(dCustom4.action, "continue_next");
assert.strictEqual(dCustom4.consecutiveFails, 4);
const dCustom5 = gpt.evaluateBatchFailureAction({
  reason: "timeout",
  consecutiveFails: 4,
  maxConsecutiveFails: 5,
});
assert.strictEqual(dCustom5.action, "halt_browser");
assert.strictEqual(dCustom5.anomalyReason, "consecutive_failures");

// 10. v1.6.14 child/minor guardrail refusal MUST NOT misclassify as quota_exceeded & MUST skip without halting browser!
const minorGuardrailMsg =
  "非常抱歉，生成的图片可能违反了关于青少年与儿童形象适当描绘的防护限制。如果你认为此判断有误，请重试或修改提示语。";
assert.strictEqual(
  gpt.detectQuotaExceeded(minorGuardrailMsg),
  "",
  "Guardrail refusal containing 图片 + 防护限制 must NEVER trigger detectQuotaExceeded!"
);
assert.ok(gpt.detectContentRefusal(minorGuardrailMsg));
assert.strictEqual(gpt.isSkipOnlyTaskReason("content_refusal", minorGuardrailMsg), true);
assert.strictEqual(gpt.isHardAccountAnomaly("content_refusal", minorGuardrailMsg), false);
assert.strictEqual(gpt.isHardAccountAnomaly("task_error", minorGuardrailMsg), false);

// Explicit quota message mentioning "cannot generate" MUST still be detected as quota_exceeded!
const quotaPlusCannotGen = "You've reached your image creation limit. I cannot generate more images right now.";
assert.ok(gpt.detectQuotaExceeded(quotaPlusCannotGen));
assert.strictEqual(gpt.isHardAccountAnomaly("quota_exceeded", quotaPlusCannotGen), true);

// Even 6 consecutive content_refusal skips NEVER increment consecutiveFails and NEVER halt browser!
let cfState = 0;
for (let i = 0; i < 6; i++) {
  const dSkip = gpt.evaluateBatchFailureAction({
    reason: "content_refusal",
    errorText: minorGuardrailMsg,
    consecutiveFails: cfState,
    maxConsecutiveFails: 3,
  });
  assert.strictEqual(dSkip.action, "skip_next");
  assert.strictEqual(dSkip.hardStop, false);
  assert.strictEqual(dSkip.skipOnly, true);
  assert.strictEqual(dSkip.countTowardFail, false);
  assert.strictEqual(dSkip.consecutiveFails, 0);
  cfState = dSkip.consecutiveFails;
}

// 11. v1.6.15 Extension context invalidated detection & native WS fallback trigger
assert.strictEqual(gpt.isExtensionContextInvalidatedMsg("Error: Extension context invalidated."), true);
assert.strictEqual(gpt.isExtensionContextInvalidatedMsg("extension-context-invalidated: Extension context invalidated."), true);
assert.strictEqual(gpt.isExtensionContextInvalidatedMsg("插件上下文失效，请刷新页面重新连接"), true);
assert.strictEqual(gpt.isExtensionContextInvalidatedMsg("network timeout"), false);

assert.strictEqual(gpt.shouldFallbackToNativeWs("extension-context-invalidated: Extension context invalidated."), true);
assert.strictEqual(gpt.shouldFallbackToNativeWs("relay-disconnected: Receiving end does not exist."), true);
assert.strictEqual(gpt.shouldFallbackToNativeWs("relay-timeout"), true);
assert.strictEqual(gpt.shouldFallbackToNativeWs("normal-close"), false);

// 12. v1.6.17 Rolling 24h 0-image quota tooltip detection ("11:13 前还可生成 0 张图像" + disabled blue send button SVG)
const fixedNow = new Date(2026, 11, 7, 9, 13, 0, 0).getTime(); // 09:13 local time
const zInfo = gpt.extractZeroImageQuotaInfo("11:13 前还可生成 0 张图像", fixedNow);
assert.ok(zInfo && zInfo.exhausted === true, "Must detect '11:13 前还可生成 0 张图像'");
assert.strictEqual(zInfo.resetTime, "11:13");
assert.ok(zInfo.cooldownHours > 2.0 && zInfo.cooldownHours < 2.2, `Expected ~2.08h until 11:18, got ${zInfo.cooldownHours}`);
assert.ok(gpt.detectQuotaExceeded("11:13 前还可生成 0 张图像").includes("11:13"));

// If reset clock is earlier than current time (e.g. 08:00 when now is 09:13), wraps to tomorrow (~22.8h)
const zWrap = gpt.extractZeroImageQuotaInfo("08:00 前还可生成 0 张图像", fixedNow);
assert.ok(zWrap && zWrap.exhausted === true);
assert.strictEqual(zWrap.resetTime, "08:00");
assert.ok(zWrap.cooldownHours > 22.5 && zWrap.cooldownHours < 23.1, `Expected ~22.87h wrap-around, got ${zWrap.cooldownHours}`);

// Without clock time -> defaults to 24h rolling cooldown
const zNoTime = gpt.extractZeroImageQuotaInfo("还可生成 0 张图像", fixedNow);
assert.ok(zNoTime && zNoTime.exhausted === true);
assert.strictEqual(zNoTime.resetTime, "");
assert.strictEqual(zNoTime.cooldownHours, 24);

// English variant
const zEn = gpt.extractZeroImageQuotaInfo("0 images remaining until 11:13 AM", fixedNow);
assert.ok(zEn && zEn.exhausted === true);
assert.strictEqual(zEn.resetTime, "11:13");

// Non-zero remaining count must NOT trigger 0-image quota!
assert.strictEqual(gpt.extractZeroImageQuotaInfo("11:13 前还可生成 2 张图像", fixedNow), null);

// Helper for rich fake DOM nodes in v1.6.17 tests
function mkEl({ tagName = "div", attrs = {}, text = "", disabled = false, closestFn = null } = {}) {
  return {
    tagName: tagName.toUpperCase(),
    innerText: text,
    textContent: text,
    disabled,
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    hasAttribute: (k) => k in attrs,
    getBoundingClientRect: () => ({ width: 40, height: 32, top: 20, left: 20 }),
    closest: closestFn || (() => null),
  };
}
function mkDoc({ readyState = "complete", bodyText = "", selectorMap = {}, byId = {} } = {}) {
  const queryAll = (sel) => {
    if (selectorMap[sel]) return selectorMap[sel];
    for (const [k, v] of Object.entries(selectorMap)) {
      if (sel === k || sel.includes(k)) return v;
    }
    return [];
  };
  return {
    readyState,
    body: { innerText: bodyText, textContent: bodyText },
    getElementById: (id) => byId[id] || null,
    querySelector: (sel) => queryAll(sel)[0] || null,
    querySelectorAll: queryAll,
  };
}

// Disabled send button containing user's exact SVG class `icon-primary-action text-composer-primary` + tooltip overlay
const disSendBtn = mkEl({
  tagName: "button",
  attrs: { disabled: "", "aria-describedby": "radix-tip-1" },
  disabled: true,
});
const svgNode = mkEl({
  tagName: "svg",
  attrs: { class: "icon-primary-action text-composer-primary" },
  closestFn: (sel) => (sel === "button" ? disSendBtn : null),
});
const tipEl = mkEl({
  tagName: "div",
  attrs: { id: "radix-tip-1", role: "tooltip" },
  text: "11:13 前还可生成 0 张图像",
});
const docWithDisabledSend = mkDoc({
  selectorMap: {
    'svg.icon-primary-action': [svgNode],
    '[role="tooltip"]': [tipEl],
  },
  byId: { "radix-tip-1": tipEl },
});
const foundDisBtn = gpt.findDisabledSendButton(docWithDisabledSend);
assert.strictEqual(foundDisBtn, disSendBtn, "Must find disabled send button via svg.icon-primary-action");
const tipText = gpt.readSendButtonTooltipText(docWithDisabledSend, foundDisBtn);
assert.ok(tipText.includes("11:13 前还可生成 0 张图像"), `Tooltip text missing: ${tipText}`);
assert.strictEqual(gpt.shouldRetrySendError({ anomaly: "not_logged_in", message: "ChatGPT 页面未登录" }), false);
assert.strictEqual(gpt.shouldRetrySendError({ message: "11:13 前还可生成 0 张图像" }), false);

// 13. v1.6.17 ChatGPT not-logged-in detection (EVEN when guest composer #prompt-textarea is visible!)
const COMPOSER_KEY = '#prompt-textarea';
const PROFILE_KEY = '[data-testid="accounts-profile-button"]';
const guestComposer = mkEl({ tagName: "div", attrs: { id: "prompt-textarea", contenteditable: "true" } });
const loginBtnHeader = mkEl({ tagName: "button", text: "登录", closestFn: (sel) => (sel.includes("header") ? {} : null) });
const signupBtnHeader = mkEl({ tagName: "button", text: "免费注册", closestFn: (sel) => (sel.includes("header") ? {} : null) });
const guestDoc = mkDoc({
  readyState: "complete",
  selectorMap: {
    [COMPOSER_KEY]: [guestComposer],
    "button, a": [loginBtnHeader, signupBtnHeader],
  },
});
const stGuest = gpt.detectChatGptLoginState(guestDoc);
assert.strictEqual(stGuest.loggedIn, false, "Guest page with composer + header 登录/免费注册 MUST be detected as loggedIn=false!");
assert.strictEqual(gpt.isLoggedOut(guestDoc), true);
assert.strictEqual(gpt.isPageReadyForChat(guestDoc), false, "Logged-out page must NOT be page_ready");

// Logged-out modal dialog over guest page
const modalDlg = mkEl({ tagName: "div", attrs: { role: "dialog" }, text: "请先登录以继续创建图像" });
const modalDoc = mkDoc({
  readyState: "complete",
  selectorMap: {
    [COMPOSER_KEY]: [guestComposer],
    '[role="dialog"], [aria-modal="true"]': [modalDlg],
    "button, a": [],
  },
});
assert.strictEqual(gpt.detectChatGptLoginState(modalDoc).loggedIn, false);

// Normal logged-in page with composer & profile button
const profileBtn = mkEl({ tagName: "button", attrs: { "data-testid": "accounts-profile-button" } });
const loggedInDoc = mkDoc({
  readyState: "complete",
  selectorMap: {
    [COMPOSER_KEY]: [guestComposer],
    [PROFILE_KEY]: [profileBtn],
    "button, a": [],
  },
});
assert.strictEqual(gpt.detectChatGptLoginState(loggedInDoc).loggedIn, true);
assert.strictEqual(gpt.isLoggedOut(loggedInDoc), false);
assert.strictEqual(gpt.isPageReadyForChat(loggedInDoc), true);

// Blank loading page -> loggedIn === null (neither false nor true)
const blankDoc = mkDoc({ readyState: "loading", selectorMap: { "button, a": [] } });
assert.strictEqual(gpt.detectChatGptLoginState(blankDoc).loggedIn, null);

// 14. v1.6.17 Guardrail false-positive & mid-generation content_refusal abort protection (B1_S2_CityBoulevard regression!)
// Bare physical words ("guardrail", "guardrails", "儿童形象", "安全系统") MUST NOT trigger detectContentRefusal!
assert.strictEqual(
  gpt.detectContentRefusal("Wide sunlit Spanish city boulevard with metallic pedestrian guardrail and sleek streetlamps"),
  "",
  "Physical road 'guardrail' must NEVER trigger content_refusal!"
);
assert.strictEqual(
  gpt.detectContentRefusal("Roadside steel guardrails curving along coastal highway"),
  "",
  "Physical 'guardrails' must NEVER trigger content_refusal!"
);
assert.strictEqual(
  gpt.detectContentRefusal("思考中：画面需要描绘一名开心的儿童形象，以及银行的安全系统监控镜头"),
  "",
  "Normal scene descriptions mentioning 儿童形象 / 安全系统 must NEVER false-trigger!"
);
assert.strictEqual(
  gpt.detectContentRefusal("Thinking: I cannot generate readable text on signs, so I will keep street signs blank"),
  "",
  "Thinking text saying 'cannot generate readable text' must NEVER false-trigger!"
);
// Authentic policy/safety guardrail refusal MUST STILL be detected!
assert.ok(gpt.detectContentRefusal("This image request triggered our safety guardrails and cannot be completed."));
assert.ok(gpt.detectContentRefusal(minorGuardrailMsg));

// evaluateRefusalDecision MUST NEVER abort while busy (loading / stopVisible / hasPendingImg / generatingText) or when images exist!
const genuineRefusal = "非常抱歉，生成的图片可能违反了关于青少年与儿童形象适当描绘的防护限制。";
assert.strictEqual(
  gpt.evaluateRefusalDecision({ loading: true, stopVisible: false, hasPendingImg: false, generatingText: false, images: [], hasActionBar: false }, genuineRefusal, { consecutiveHits: 5 }).action,
  "ignore_busy",
  "Must NEVER trigger content_refusal while image-gen loading board is active!"
);
assert.strictEqual(
  gpt.evaluateRefusalDecision({ loading: false, stopVisible: true, hasPendingImg: false, generatingText: false, images: [], hasActionBar: false }, genuineRefusal, { consecutiveHits: 5 }).action,
  "ignore_busy",
  "Must NEVER trigger content_refusal while Stop button is visible!"
);
assert.strictEqual(
  gpt.evaluateRefusalDecision({ loading: false, stopVisible: false, hasPendingImg: true, generatingText: false, images: [], hasActionBar: false }, genuineRefusal, { consecutiveHits: 5 }).action,
  "ignore_busy",
  "Must NEVER trigger content_refusal while pending image is rendering!"
);
assert.strictEqual(
  gpt.evaluateRefusalDecision({ loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, images: [{ src: "blob:x" }], hasActionBar: true }, genuineRefusal, { consecutiveHits: 5 }).action,
  "ignore_has_images",
  "Must NEVER trigger content_refusal when generated image already exists!"
);
// When stopped & no images: with action bar -> immediate refuse; without action bar -> 1st poll waits, 2nd confirms!
assert.strictEqual(
  gpt.evaluateRefusalDecision({ loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, images: [], hasActionBar: true }, genuineRefusal, { consecutiveHits: 1 }).action,
  "refuse"
);
assert.strictEqual(
  gpt.evaluateRefusalDecision({ loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, images: [], hasActionBar: false }, genuineRefusal, { consecutiveHits: 1 }).action,
  "confirm_wait"
);
assert.strictEqual(
  gpt.evaluateRefusalDecision({ loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, images: [], hasActionBar: false }, genuineRefusal, { consecutiveHits: 2 }).action,
  "refuse"
);

// 15. v1.6.17 Real ChatGPT Octane / unauth-mweb DOM unauthenticated detection (captured from live browser!)
const octaneAnonDoc = mkDoc({
  readyState: "complete",
  selectorMap: { "button, a": [] },
});
octaneAnonDoc.documentElement = mkEl({
  tagName: "html",
  attrs: {
    "data-conversation-retry-owner": '{"mode":"anonymous","sessionEpoch":"93141d66-fbef-4ef9-a6d7-422ca2ba1f8c"}',
    "data-octane-conversation-route-stylesheets": '["/unauth-mweb/assets/stylex-remaining-modern-bE6szE9a.css"]',
  },
});
const stOctaneAnon = gpt.detectChatGptLoginState(octaneAnonDoc);
assert.strictEqual(stOctaneAnon.loggedIn, false, "Octane data-conversation-retry-owner mode=anonymous MUST be detected as loggedIn=false!");
assert.strictEqual(gpt.isLoggedOut(octaneAnonDoc), true);
assert.strictEqual(gpt.isPageReadyForChat(octaneAnonDoc), false);

// Octane unauth-mweb stylesheet alone (even without retry-owner) -> loggedIn=false
const octaneCssDoc = mkDoc({ readyState: "complete", selectorMap: { "button, a": [] } });
octaneCssDoc.documentElement = mkEl({
  tagName: "html",
  attrs: { "data-octane-content-reference-stylesheet": "/unauth-mweb/assets/stylex-remaining-modern.css" },
});
assert.strictEqual(gpt.detectChatGptLoginState(octaneCssDoc).loggedIn, false);

// Octane feature button with aria-label="创建图像。登录后使用。" -> loggedIn=false
const featureBtn = mkEl({ tagName: "button", attrs: { "aria-label": "创建图像。登录后使用。" }, text: "创建图像 登录" });
const octaneFeatureDoc = mkDoc({
  readyState: "complete",
  selectorMap: {
    'button[aria-label*="登录后使用"]': [featureBtn],
    "button, a": [],
  },
});
assert.strictEqual(gpt.detectChatGptLoginState(octaneFeatureDoc).loggedIn, false);

// Octane sidebar promo text ("获取为你量身定制的回复 / 登录后即可获取基于已保存聊天的回答，还能创建图像、上传文件。") -> loggedIn=false
const sidebarPromoDoc = mkDoc({
  readyState: "complete",
  bodyText: "获取为你量身定制的回复 登录后即可获取基于已保存聊天的回答，还能创建图像、上传文件。",
  selectorMap: { "button, a": [] },
});
assert.strictEqual(gpt.detectChatGptLoginState(sidebarPromoDoc).loggedIn, false);

// Authenticated Octane page (mode="authenticated", no /unauth-, has composer) -> loggedIn=true!
const octaneAuthDoc = mkDoc({
  readyState: "complete",
  selectorMap: {
    [COMPOSER_KEY]: [guestComposer],
    "button, a": [],
  },
});
octaneAuthDoc.documentElement = mkEl({
  tagName: "html",
  attrs: {
    "data-conversation-retry-owner": '{"mode":"authenticated","sessionEpoch":"abc"}',
    "data-octane-conversation-route-stylesheets": '["/assets/stylex-modern.css"]',
  },
});
assert.strictEqual(gpt.detectChatGptLoginState(octaneAuthDoc).loggedIn, true);
assert.strictEqual(gpt.isPageReadyForChat(octaneAuthDoc), true);

// 16. v1.6.17 Cross-Task Anti-Contamination (A -> B -> C image mixup prevention!)
// 16a: When Task B's user bubble has NOT mounted yet (userCount === baselineUserCount === 1),
// inspectTurnState MUST NEVER fall back to Task A's bubble (userBubbles[0]) and steal Task A's image!
const uTaskA = {
  id: "u_task_a",
  innerText: "RAW unretouched live-action DSLR photograph, 9:16 vertical, Mateo standing outside old stone church door holding red umbrella in pouring rain",
};
const imgTaskA = {
  src: "https://chatgpt.com/backend-api/estuary/content?id=file_0000aaaa1111bbbb&sig=OLD_SIG_1",
  alt: "Generated image",
  naturalWidth: 1024,
  naturalHeight: 1536,
  complete: true,
  closest: () => null,
};
const domOrderA = [uTaskA, imgTaskA];
uTaskA.compareDocumentPosition = (el) => (domOrderA.indexOf(el) > domOrderA.indexOf(uTaskA) ? 4 : 2);
const docTaskAStillOnScreen = {
  body: { innerText: "" },
  querySelectorAll(sel) {
    if (sel.includes("user-message-bubble") || sel.includes('data-turn="user"')) return [uTaskA];
    if (sel.includes("generated-image-gallery")) return [imgTaskA];
    return [];
  },
};
const stTaskBWait = gpt.inspectTurnState(docTaskAStillOnScreen, 1, 128, 1);
assert.strictEqual(stTaskBWait.hasOwnUserBubble, false, "Task B bubble has not mounted yet (userCount=1 == baseline=1)!");
assert.strictEqual(stTaskBWait.images.length, 0, "MUST NEVER steal Task A's image for Task B!");

// 16b: When userCount === 0 (clean chat before send or during SPA transition), stray <main> images MUST NEVER be harvested!
const docNoUserBubble = {
  body: { innerText: "" },
  querySelectorAll(sel) {
    if (sel.includes("generated-image-gallery")) return [imgTaskA];
    return [];
  },
};
const stNoUser = gpt.inspectTurnState(docNoUserBubble, 0, 128, 0);
assert.strictEqual(stNoUser.hasOwnUserBubble, false);
assert.strictEqual(stNoUser.images.length, 0, "Must NEVER harvest images when current task has 0 user bubbles!");

// 16c: Session harvested / baseline image identity exclusion survives refreshed CDN signature query params!
const keysOld = gpt.extractImageIdentityKeys("https://chatgpt.com/backend-api/estuary/content?id=file_0000aaaa1111bbbb&sig=OLD_SIG_1");
const keysRefreshed = gpt.extractImageIdentityKeys("https://chatgpt.com/backend-api/estuary/content?id=file_0000aaaa1111bbbb&sig=NEW_SIG_2");
assert.ok(keysOld.includes("id:file_0000aaaa1111bbbb"));
assert.ok(keysRefreshed.includes("id:file_0000aaaa1111bbbb"));

const uTaskB = {
  id: "u_task_b",
  innerText: "RAW unretouched live-action DSLR photograph, 9:16 vertical, Elena crying quietly inside sunlit kitchen holding broken ceramic cup",
};
const imgTaskARefreshed = {
  src: "https://chatgpt.com/backend-api/estuary/content?id=file_0000aaaa1111bbbb&sig=NEW_SIG_2",
  alt: "Generated image",
  naturalWidth: 1024,
  naturalHeight: 1536,
  complete: true,
  closest: () => null,
};
const imgTaskBReal = {
  src: "https://chatgpt.com/backend-api/estuary/content?id=file_0000cccc2222dddd&sig=SIG_B",
  alt: "Generated image",
  naturalWidth: 1024,
  naturalHeight: 1536,
  complete: true,
  closest: () => null,
};
const domOrderB = [uTaskB, imgTaskARefreshed, imgTaskBReal];
uTaskB.compareDocumentPosition = (el) => (domOrderB.indexOf(el) > domOrderB.indexOf(uTaskB) ? 4 : 2);
const docTaskBWithOldAndNew = {
  body: { innerText: "" },
  querySelectorAll(sel) {
    if (sel.includes("user-message-bubble") || sel.includes('data-turn="user"')) return [uTaskB];
    if (sel.includes("generated-image-gallery")) return [imgTaskARefreshed, imgTaskBReal];
    return [];
  },
};
const stExcluded = gpt.inspectTurnState(docTaskBWithOldAndNew, 0, 128, 0, {
  excludeImgKeys: new Set(keysOld),
  expectedPromptText: uTaskB.innerText,
});
assert.strictEqual(stExcluded.promptMismatch, false);
assert.strictEqual(stExcluded.images.length, 1);
assert.strictEqual(stExcluded.images[0], imgTaskBReal, "Excluded Task A image (even with refreshed sig) must be skipped, keeping only Task B's image!");

// 16d: Prompt fingerprint ownership guard rejects Task A's bubble even when sharing the exact same DSLR style prefix!
assert.strictEqual(gpt.doesUserBubbleMatchPrompt(uTaskA, uTaskA.innerText), true);
assert.strictEqual(gpt.doesUserBubbleMatchPrompt(uTaskA, uTaskB.innerText), false, "Shared DSLR prefix with different scene body MUST detect prompt mismatch!");
const stMismatch = gpt.inspectTurnState(docTaskAStillOnScreen, 0, 128, 0, {
  expectedPromptText: uTaskB.innerText,
});
assert.strictEqual(stMismatch.promptMismatch, true);
assert.strictEqual(stMismatch.images.length, 0, "Prompt mismatch MUST block harvesting images!");

// 16e: queryTopLevelNodes deduplicates nested Octane <article data-turn="user"><div data-message-author-role="user"> to 1 turn!
const outerArticle = { tagName: "ARTICLE", parentElement: null };
const innerMsgDiv = { tagName: "DIV", parentElement: outerArticle };
const nestedDoc = { querySelectorAll: () => [outerArticle, innerMsgDiv] };
assert.strictEqual(gpt.queryTopLevelNodes(nestedDoc, '[data-turn="user"]').length, 1);

// 16f: isCleanNewChatState catches old /c/ path & leftover turns/images, and passes ONLY on truly clean "/"
assert.strictEqual(gpt.isCleanNewChatState(docTaskAStillOnScreen, "/c/conv-old", "/c/conv-old").clean, false);
const cleanHomeDoc = { body: { innerText: "" }, querySelectorAll: () => [] };
assert.strictEqual(gpt.isCleanNewChatState(cleanHomeDoc, "/c/conv-old", "/c/conv-old").clean, false, "Still on /c/conv-old must NOT be clean!");
assert.strictEqual(gpt.isCleanNewChatState(cleanHomeDoc, "/", "/c/conv-old").clean, true);

// 16g: Home-page template/starter gallery images must NOT be mistaken for generated output!
const homeTemplateImg = {
  src: "https://cdn.oaistatic.com/template_anime.png",
  alt: "Anime reaction GIF",
  naturalWidth: 512,
  naturalHeight: 512,
  complete: true,
  closest: (sel) => (sel.includes("template") ? {} : null),
};
assert.strictEqual(gpt.isLikelyGeneratedImg(homeTemplateImg, null, 128), false);

// 17. v1.8.3 ChatGPT file attachment limit banner ("你已达到文件附件数量限制 / 升级订阅即可立即添加更多文件，或在 12月8日 22:01 后重试")
const attachNow = new Date(2026, 11, 7, 22, 4, 0, 0); // 2026-12-07 22:04 local time
const zhAttachBanner = "你已达到文件附件数量限制\n升级订阅即可立即添加更多文件，或在 12月8日 22:01 后重试";
const upInfoZh = gpt.extractUploadQuotaLimitInfo(zhAttachBanner, attachNow);
assert.ok(upInfoZh && upInfoZh.exhausted === true, "Must detect ChatGPT file attachment limit banner!");
assert.strictEqual(upInfoZh.resetTime, "12月8日 22:01");
const expectedUntilZh = Math.round((new Date(2026, 11, 8, 22, 1, 0, 0).getTime() + 5 * 60 * 1000) / 1000);
assert.strictEqual(upInfoZh.cooldownUntilTs, expectedUntilZh, "cooldownUntilTs must equal 12月8日 22:01 + 5min buffer!");
assert.ok(upInfoZh.cooldownHours >= 23.9 && upInfoZh.cooldownHours <= 24.2, `Expected ~24.03h, got ${upInfoZh.cooldownHours}`);
assert.ok(gpt.detectUploadQuotaExceeded(zhAttachBanner).includes("12月8日 22:01"));
assert.strictEqual(gpt.isHardAccountAnomaly("upload_quota_exceeded", upInfoZh.message), true);
assert.strictEqual(gpt.isHardAccountAnomaly("task_error", zhAttachBanner), true);
assert.strictEqual(gpt.isSkipOnlyTaskReason("task_error", zhAttachBanner), false);
assert.strictEqual(
  gpt.shouldRetrySendError(Object.assign(new Error(upInfoZh.message), { anomaly: "upload_quota_exceeded", hardStop: true })),
  false
);
const dAttach = gpt.evaluateBatchFailureAction({
  reason: "upload_quota_exceeded",
  errorText: upInfoZh.message,
  hardStop: true,
  consecutiveFails: 0,
  maxConsecutiveFails: 3,
});
assert.strictEqual(dAttach.action, "halt_browser");
assert.strictEqual(dAttach.hardStop, true);
assert.strictEqual(dAttach.anomalyReason, "upload_quota_exceeded");
assert.strictEqual(dAttach.consecutiveFails, 0);

// Year rollover: Dec 31 22:04 -> "或在 1月1日 22:01 后重试" must resolve to next year Jan 1 (~24h)
const dec31Now = new Date(2026, 11, 31, 22, 4, 0, 0);
const upInfoRollover = gpt.extractUploadQuotaLimitInfo(
  "你已达到文件附件数量限制 升级订阅即可立即添加更多文件，或在 1月1日 22:01 后重试",
  dec31Now
);
assert.ok(upInfoRollover && upInfoRollover.resetTime === "1月1日 22:01");
assert.ok(upInfoRollover.cooldownHours >= 23.9 && upInfoRollover.cooldownHours <= 24.2, `Year rollover expected ~24h, got ${upInfoRollover.cooldownHours}`);

// Chinese time-only reset ("请在 23:30 后重试")
const upInfoClockOnly = gpt.extractUploadQuotaLimitInfo("你已达到文件附件数量限制，请在 23:30 后重试", attachNow);
assert.ok(upInfoClockOnly && upInfoClockOnly.resetTime === "23:30");
assert.ok(upInfoClockOnly.cooldownHours >= 1.4 && upInfoClockOnly.cooldownHours <= 1.7);

// English date + 12h clock variant
const enAttachBanner = "You've reached your file attachment limit. Upgrade to add more files, or try again after Dec 8 at 10:01 PM.";
const upInfoEn = gpt.extractUploadQuotaLimitInfo(enAttachBanner, attachNow);
assert.ok(upInfoEn && upInfoEn.exhausted === true);
assert.strictEqual(upInfoEn.resetTime, "12月8日 22:01");
assert.strictEqual(upInfoEn.cooldownUntilTs, expectedUntilZh);

// Banner without reset time -> defaults to 24h cooldown from now (v2.1.47 feedback-driven quota spec)
const upInfoNoTime = gpt.extractUploadQuotaLimitInfo("你已达到文件附件数量限制，请升级订阅", attachNow);
assert.ok(upInfoNoTime && upInfoNoTime.exhausted === true);
assert.strictEqual(upInfoNoTime.resetTime, "");
assert.strictEqual(upInfoNoTime.cooldownHours, 24);
assert.strictEqual(upInfoNoTime.cooldownUntilTs, Math.round(attachNow.getTime() / 1000) + 24 * 3600);

// Unrelated distant date in text must NOT be parsed as attachment reset time
const upInfoDistantDate = gpt.extractUploadQuotaLimitInfo(
  "活动在 10月1日 08:00 举行。" + "x".repeat(150) + "你已达到文件附件数量限制",
  attachNow
);
assert.ok(upInfoDistantDate && upInfoDistantDate.exhausted === true);
assert.strictEqual(upInfoDistantDate.resetTime, "");

// getNonComposerAlertText captures banner placed inside <form> above #prompt-textarea while skipping prompt text
const promptNode = { nodeType: 1, tagName: "DIV", childNodes: [{ nodeType: 3, nodeValue: "RAW live-action prompt text" }] };
const bannerNode = {
  nodeType: 1,
  tagName: "DIV",
  childNodes: [
    { nodeType: 3, nodeValue: "你已达到文件附件数量限制" },
    { nodeType: 3, nodeValue: "升级订阅即可立即添加更多文件，或在 12月8日 22:01 后重试" },
  ],
};
const formNode = { nodeType: 1, tagName: "FORM", childNodes: [bannerNode, promptNode] };
const composerBannerDoc = {
  body: { nodeType: 1, tagName: "BODY", childNodes: [formNode] },
  querySelectorAll: (sel) => (sel.includes("#prompt-textarea") ? [promptNode] : []),
};
const capturedAlert = gpt.getNonComposerAlertText(composerBannerDoc);
assert.ok(capturedAlert.includes("你已达到文件附件数量限制"), `Expected banner text captured, got: ${capturedAlert}`);
assert.ok(capturedAlert.includes("12月8日 22:01"), `Expected reset time captured, got: ${capturedAlert}`);
assert.ok(!capturedAlert.includes("RAW live-action prompt text"), "Prompt textarea text must still be excluded!");
assert.ok(gpt.extractUploadQuotaLimitInfo(capturedAlert, attachNow)?.resetTime === "12月8日 22:01");

// 18. v1.9.1 Anti-Duplicate Image Upload (grey skeleton tiles, network upload telemetry, height expansion, input consumed & no CDP double-fire)
{
const dedupedPaths = gpt.dedupeUploadPaths([
  "D:\\proj\\A.png",
  "d:/proj/a.png",
  "D:\\proj\\B.png",
  "",
  "D:\\proj\\C.png",
  "D:\\proj\\B.png",
]);
assert.deepStrictEqual(dedupedPaths, ["D:\\proj\\A.png", "D:\\proj\\B.png", "D:\\proj\\C.png"]);

// 18a: ChatGPT 2026 grey skeleton squares above #prompt-textarea (no <img> yet, no animate-spin!) MUST be detected!
const fakeFormBefore = {
  getBoundingClientRect: () => ({ top: 400, bottom: 510, width: 520, height: 110 }),
  querySelectorAll: () => [],
  querySelector: () => null,
};
const fakeComposerBox = {
  tagName: "DIV",
  innerText: "",
  getBoundingClientRect: () => ({ top: 420, bottom: 480, left: 200, right: 700, width: 500, height: 60 }),
  closest: () => fakeFormBefore,
};
const docBeforeUpload = {
  querySelector: (sel) => (sel.includes("prompt-textarea") ? fakeComposerBox : (sel === "form" ? fakeFormBefore : null)),
  querySelectorAll: () => [],
};
const snapBefore = gpt.snapshotComposerAttachments(docBeforeUpload);
assert.strictEqual(snapBefore.previewImgs, 0);
assert.strictEqual(snapBefore.skeletonTiles, 0);
assert.strictEqual(snapBefore.formHeight, 110);
assert.strictEqual(snapBefore.sendBtnReady, false);

// Simulate 3 grey uploading squares rendered above #prompt-textarea (no <img>, no remove button, no animate-spin!)
const greyTile1 = { tagName: "DIV", innerText: "", parentElement: null, getBoundingClientRect: () => ({ top: 300, bottom: 396, width: 96, height: 96 }), querySelector: () => null };
const greyTile2 = { tagName: "DIV", innerText: "", parentElement: null, getBoundingClientRect: () => ({ top: 300, bottom: 396, width: 96, height: 96 }), querySelector: () => null };
const greyTile3 = { tagName: "DIV", innerText: "", parentElement: null, getBoundingClientRect: () => ({ top: 300, bottom: 396, width: 96, height: 96 }), querySelector: () => null };
const fakeSendBtnEnabled = { disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 32, height: 32 }) };
const fakeFormGreyTiles = {
  getBoundingClientRect: () => ({ top: 285, bottom: 510, width: 520, height: 225 }),
  querySelectorAll: (sel) => {
    if (sel === "div, span") return [greyTile1, greyTile2, greyTile3];
    return [];
  },
  querySelector: (sel) => (sel.includes("send-button") ? fakeSendBtnEnabled : null),
};
const fakeComposerDuring = Object.assign({}, fakeComposerBox, { closest: () => fakeFormGreyTiles });
const docDuringGreyUpload = {
  querySelector: (sel) => (sel.includes("prompt-textarea") ? fakeComposerDuring : (sel === "form" ? fakeFormGreyTiles : null)),
  querySelectorAll: () => [],
};
const snapGrey = gpt.snapshotComposerAttachments(docDuringGreyUpload);
assert.strictEqual(snapGrey.skeletonTiles, 3, "Must detect all 3 grey square placeholders above composer!");
assert.strictEqual(snapGrey.formHeight, 225);
assert.strictEqual(snapGrey.sendBtnReady, true);
assert.strictEqual(gpt.addedAttachmentCount(snapBefore, snapGrey), 3);
assert.strictEqual(gpt.addedConcreteAttachmentCount(snapBefore, snapGrey), 0, "Grey placeholders are not yet concrete loaded images");
assert.strictEqual(gpt.hasNewAttachment(snapBefore, snapGrey), true);

// 18b: detectUploadChannelAccepted locks the channel on ANY of the 6 signals (preventing fallback cascade to 15 duplicates!)
const baseState = { snap: snapBefore, spinners: 0, netStarted: 0, formHeight: 110, sendBtnReady: false };
assert.deepStrictEqual(
  gpt.detectUploadChannelAccepted(baseState, snapBefore, { startedCount: 0 }, 0, false),
  { accepted: false, reason: "" }
);
assert.deepStrictEqual(
  gpt.detectUploadChannelAccepted(baseState, snapBefore, { startedCount: 3 }, 0, false),
  { accepted: true, reason: "net_upload_started" }
);
assert.deepStrictEqual(
  gpt.detectUploadChannelAccepted(baseState, snapGrey, { startedCount: 0 }, 0, false),
  { accepted: true, reason: "dom_attachment_added" }
);
assert.deepStrictEqual(
  gpt.detectUploadChannelAccepted(baseState, snapBefore, { startedCount: 0 }, 1, false),
  { accepted: true, reason: "uploading_spinner" }
);
assert.deepStrictEqual(
  gpt.detectUploadChannelAccepted(baseState, Object.assign({}, snapBefore, { formHeight: 170 }), { startedCount: 0 }, 0, false),
  { accepted: true, reason: "form_height_expanded" }
);
assert.deepStrictEqual(
  gpt.detectUploadChannelAccepted(baseState, Object.assign({}, snapBefore, { sendBtnReady: true }), { startedCount: 0 }, 0, false),
  { accepted: true, reason: "send_btn_activated" }
);
assert.deepStrictEqual(
  gpt.detectUploadChannelAccepted(baseState, snapBefore, { startedCount: 0 }, 0, true),
  { accepted: false, reason: "" },
  "v1.9.12: bare input_consumed with zero DOM/network/spinner/height must NOT lock channel!"
);

// 18c: Verify flow-proxy.js & chatgpt-ui.js source guards against double-dispatch
const fs = require("fs");
const path = require("path");
const gptSrc = fs.readFileSync(path.join(__dirname, "../extension/injects/chatgpt-ui.js"), "utf8");
const proxySrc = fs.readFileSync(path.join(__dirname, "../extension/injects/flow-proxy.js"), "utf8");
assert.ok(proxySrc.includes("__flowGptUploadNet"), "flow-proxy.js must expose __flowGptUploadNet telemetry!");
assert.ok(proxySrc.includes("isChatGptFileUploadRequest"), "flow-proxy.js must detect ChatGPT upload requests!");
assert.ok(!gptSrc.includes('rankFileInputs(document).slice(0, 4)'), "dt_input must NOT blast 4 file inputs in a loop!");
assert.ok(gptSrc.includes("detectUploadChannelAccepted"), "chatgpt-ui.js must gate fallback channels via detectUploadChannelAccepted!");
}

// 19. v1.9.3 Configurable reference image upload wait timeout (default 180s = 180000ms, clamped 30s..900s)
assert.strictEqual(gpt.DEFAULT_UPLOAD_TIMEOUT_MS, 180000);
assert.strictEqual(gpt.resolveUploadTimeoutMs(undefined), 180000);
assert.strictEqual(gpt.resolveUploadTimeoutMs({}), 180000);
assert.strictEqual(gpt.resolveUploadTimeoutMs({ upload_timeout_ms: 360000 }), 360000);
assert.strictEqual(gpt.resolveUploadTimeoutMs({ upload_timeout_sec: 240 }), 240000);
assert.strictEqual(gpt.resolveUploadTimeoutMs(5000), 30000, "Must clamp minimum upload timeout to 30s");
assert.strictEqual(gpt.resolveUploadTimeoutMs(9999999), 900000, "Must clamp maximum upload timeout to 900s");

// 20. v1.9.4 Prevent bogus auto-nudge when image is already created/loading on slow network
assert.strictEqual(gpt.DEFAULT_IMAGE_LOAD_GRACE_MS, 45000);
assert.strictEqual(gpt.resolveImageLoadGraceMs(undefined), 45000);
assert.strictEqual(gpt.resolveImageLoadGraceMs({ image_load_grace_ms: 90000 }), 90000);
assert.strictEqual(gpt.resolveImageLoadGraceMs({ image_load_grace_sec: 120 }), 120000);
assert.strictEqual(gpt.resolveImageLoadGraceMs(2000), 10000, "Must clamp min image load grace to 10s");
assert.strictEqual(gpt.resolveImageLoadGraceMs(999999), 300000, "Must clamp max image load grace to 300s");

const realCaptionZh = "图片生成成功\n已生成 9:16 竖版电影质感画面，Lucía 怀抱装有两只金黄色小鸭子的草编篮，保留红色格纹衬衫。";
assert.strictEqual(gpt.IMAGE_CREATED_TEXT_RE.test(realCaptionZh), true);
assert.strictEqual(gpt.IMAGE_CREATED_TEXT_RE.test("Image created"), true);
assert.strictEqual(gpt.IMAGE_CREATED_TEXT_RE.test("好的，请问您需要什么风格的图片？"), false);

// When ChatGPT outputs "图片生成成功 / 已生成..." or renders an image card, evaluateWaitDecision MUST wait >=90s and NEVER trigger "no_image" auto-nudge!
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, imageCreatedText: true, hasImageCard: true, hasActionBar: true, images: [], replyText: realCaptionZh },
    { elapsedSinceSendMs: 65000, idleMs: 50000, idleGraceWithActionBarMs: 45000 }
  ),
  "wait_image_load"
);
assert.strictEqual(
  gpt.evaluateWaitDecision(
    { assistantsCount: 1, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, imageCreatedText: true, hasImageCard: false, hasActionBar: true, images: [], replyText: realCaptionZh },
    { elapsedSinceSendMs: 120000, idleMs: 95000, idleGraceWithActionBarMs: 45000 }
  ),
  "image_load_timeout",
  "Must return image_load_timeout (never no_image auto-nudge) when image creation was already confirmed!"
);

// inspectTurnState catches "图片生成成功" + "编辑" button image card & slow-loading assistant <img>
{
  const uMsg = { id: "u_duck", innerText: "Lucía holding wicker basket with two yellow ducklings in Spanish market" };
  const editBtn = { innerText: "编辑", getAttribute: () => null, getBoundingClientRect: () => ({ width: 42, height: 24 }) };
  const slowImg = {
    src: "https://cdn.chatgpt.com/slow-load-duck.png",
    alt: "",
    naturalWidth: 0,
    naturalHeight: 0,
    width: 0,
    height: 0,
    complete: false,
    closest: (sel) => (sel.includes("assistant") ? aMsg : null),
  };
  const aMsg = {
    innerText: realCaptionZh,
    querySelector: () => null,
    querySelectorAll: (sel) => (sel === "button" ? [editBtn] : []),
  };
  const order = [uMsg, aMsg, slowImg];
  uMsg.compareDocumentPosition = (el) => (order.indexOf(el) > order.indexOf(uMsg) ? 4 : 2);
  const slowDoc = {
    body: { innerText: realCaptionZh },
    querySelectorAll: (sel) => {
      if (sel.includes("generated-image-gallery")) return [slowImg];
      if (sel.includes("user-message-bubble")) return [uMsg];
      if (sel.includes('conversation-role="assistant"')) return [aMsg];
      return [];
    },
  };
  const stSlow = gpt.inspectTurnState(slowDoc, 0, 128, 0);
  assert.strictEqual(stSlow.hasPendingImg, true, "Slow-loading assistant <img> must set hasPendingImg=true!");
  assert.strictEqual(stSlow.imageCreatedText, true, "Caption '图片生成成功' must set imageCreatedText=true!");
  assert.strictEqual(stSlow.hasImageCard, true, "Image card '编辑' button must set hasImageCard=true!");
}

// 21. v1.9.7 Guaranteed image download: octet-stream magic-byte sniffing, ACK delivery, and background auto-reload fix
{
  const fs = require("fs");
  const path = require("path");
  assert.match(gpt.GPT_SCRIPT_VERSION, /^\d+\.\d+\.\d+$/);

  // 21a: PNG bytes served as application/octet-stream MUST be decoded as image/png (not dropped!)
  const pngBytes = new Uint8Array(160);
  pngBytes.set([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A], 0);
  assert.strictEqual(gpt.detectImageMimeFromBytes(pngBytes, "application/octet-stream"), "image/png");
  const pngParsed = gpt.arrayBufferToImageDataUrl(pngBytes, "application/octet-stream");
  assert.ok(pngParsed && pngParsed.dataUrl.startsWith("data:image/png;base64,") && pngParsed.ext === "png");

  // 21b: WEBP bytes served with empty MIME MUST be decoded as image/webp
  const webpBytes = new Uint8Array(160);
  webpBytes.set([0x52, 0x49, 0x46, 0x46, 0x20, 0x00, 0x00, 0x00, 0x57, 0x45, 0x42, 0x50], 0);
  assert.strictEqual(gpt.detectImageMimeFromBytes(webpBytes, ""), "image/webp");
  const webpParsed = gpt.arrayBufferToImageDataUrl(webpBytes, "");
  assert.ok(webpParsed && webpParsed.dataUrl.startsWith("data:image/webp;base64,") && webpParsed.ext === "webp");

  // 21c: JPEG bytes served as binary/octet-stream MUST be decoded as image/jpeg
  const jpgBytes = new Uint8Array(160);
  jpgBytes.set([0xFF, 0xD8, 0xFF, 0xE0], 0);
  assert.strictEqual(gpt.detectImageMimeFromBytes(jpgBytes, "binary/octet-stream"), "image/jpeg");

  // 21d: HTML / JSON error pages MUST be rejected (even if >= 100 bytes)
  const htmlBytes = Buffer.from("  <!DOCTYPE html><html><body>Login required" + " ".repeat(120) + "</body></html>", "utf8");
  assert.strictEqual(gpt.detectImageMimeFromBytes(htmlBytes, "image/png"), "");
  assert.strictEqual(gpt.arrayBufferToImageDataUrl(htmlBytes, "image/png"), null);

  const jsonBytes = Buffer.from('{"error":"expired_signature","detail":"' + "x".repeat(120) + '"}', "utf8");
  assert.strictEqual(gpt.detectImageMimeFromBytes(jsonBytes, "application/octet-stream"), "");
  assert.strictEqual(gpt.arrayBufferToImageDataUrl(jsonBytes, "application/octet-stream"), null);

  // 21e: Caption "图片已生成" (from real ChatGPT UI) matches IMAGE_CREATED_TEXT_RE
  assert.strictEqual(gpt.IMAGE_CREATED_TEXT_RE.test("图片已生成\n已按要求生成 1:1 正方形高清产品摄影图"), true);

  // 21f: Source checks for ACK delivery, WS wait, 120s bg timeout & background.js idle auto-reload
  const gptSrc = fs.readFileSync(path.join(__dirname, "../extension/injects/chatgpt-ui.js"), "utf8");
  const bgSrc = fs.readFileSync(path.join(__dirname, "../extension/background.js"), "utf8");
  assert.ok(gptSrc.includes("deliverGptTaskResult"), "chatgpt-ui.js must deliver results via deliverGptTaskResult!");
  assert.ok(gptSrc.includes("gpt_task_result_ack"), "chatgpt-ui.js must handle gpt_task_result_ack!");
  assert.ok(gptSrc.includes("waitForWsOpen"), "chatgpt-ui.js must wait for WS reconnect before sending result!");
  assert.ok(gptSrc.includes('action === "fetchImageDataUrl" ? 120000'), "fetchImageDataUrl timeout must be 120s!");
  assert.ok(/const BG_SCRIPT_VERSION = "\d+\.\d+\.\d+/.test(bgSrc), "background.js must declare semver BG_SCRIPT_VERSION!");
  assert.ok(!bgSrc.includes("activeKeepAwakeCount > 0 || activeWsRelayCount > 0"), "background.js must NOT block idle auto-reload on activeWsRelayCount!");
}

// 22. v1.9.10 Fix 100s false upload stall when 3/3 thumbnails are already loaded (bgThumb / hover overlay / lingering animate-pulse)
{
  const beforeSnap = { previewImgs: 0, bgThumbs: 0, removeBtns: 0, chips: 0, skeletonTiles: 0, formHeight: 110, sendBtnReady: false };

  // 22a: Real ChatGPT card structure: 3 uploaded thumbnails with <img> + 96x96 hover overlay <div> + lingering animate-pulse background <div>
  const makeLoadedCard = (idx) => {
    const rect = { left: 200 + idx * 104, right: 296 + idx * 104, top: 300, bottom: 396, width: 96, height: 96 };
    const img = {
      tagName: "IMG",
      src: `blob:https://chatgpt.com/thumb-${idx}`,
      alt: "Uploaded image",
      naturalWidth: 512,
      naturalHeight: 512,
      complete: true,
      getBoundingClientRect: () => rect,
    };
    const pulseBg = {
      tagName: "DIV",
      className: "absolute inset-0 animate-pulse bg-gray-200",
      innerText: "",
      getBoundingClientRect: () => rect,
      querySelector: () => null,
      querySelectorAll: () => [],
    };
    const hoverOverlay = {
      tagName: "DIV",
      className: "absolute inset-0 rounded-xl",
      innerText: "",
      getBoundingClientRect: () => rect,
      querySelector: () => null,
      querySelectorAll: () => [],
    };
    const card = {
      tagName: "DIV",
      getBoundingClientRect: () => rect,
      querySelectorAll: (sel) => (sel === "img" ? [img] : []),
    };
    img.parentElement = card;
    pulseBg.parentElement = card;
    hoverOverlay.parentElement = card;
    return { card, img, pulseBg, hoverOverlay };
  };

  const c1 = makeLoadedCard(0);
  const c2 = makeLoadedCard(1);
  const c3 = makeLoadedCard(2);
  const allImgs = [c1.img, c2.img, c3.img];
  const allPulses = [c1.pulseBg, c2.pulseBg, c3.pulseBg];
  const allOverlays = [c1.hoverOverlay, c2.hoverOverlay, c3.hoverOverlay];
  const sendBtn = { disabled: false, getAttribute: () => null, getBoundingClientRect: () => ({ width: 32, height: 32 }) };

  const formLoaded = {
    getBoundingClientRect: () => ({ top: 285, bottom: 510, width: 520, height: 225 }),
    querySelectorAll: (sel) => {
      if (sel === "img") return allImgs;
      if (sel.includes("animate-pulse")) return allPulses;
      if (sel === "div, span") return [...allPulses, ...allOverlays];
      return [];
    },
    querySelector: (sel) => (sel.includes("send-button") ? sendBtn : null),
  };
  const composerLoaded = {
    tagName: "DIV",
    innerText: "",
    getBoundingClientRect: () => ({ top: 420, bottom: 480, left: 200, right: 700, width: 500, height: 60 }),
    closest: () => formLoaded,
  };
  const docLoaded3 = {
    querySelector: (sel) => (sel.includes("prompt-textarea") ? composerLoaded : (sel === "form" ? formLoaded : null)),
    querySelectorAll: (sel) => {
      if (sel.includes("animate-pulse")) return allPulses;
      return [];
    },
  };

  const snapLoaded = gpt.snapshotComposerAttachments(docLoaded3);
  assert.strictEqual(snapLoaded.previewImgs, 3, "Must count 3 concrete preview images");
  assert.strictEqual(snapLoaded.skeletonTiles, 0, "Hover overlays & covered animate-pulse MUST NOT be counted as skeletonTiles!");
  assert.strictEqual(snapLoaded.sendBtnReady, true);
  assert.strictEqual(gpt.countUploadingSpinners(docLoaded3), 0, "Covered animate-pulse inside loaded thumb card MUST NOT count as uploading spinner!");

  // 22b: evaluateUploadSettleState immediately settles when 3/3 ready + net idle (even if stray skelDelta/softSpin lingered!)
  const settleClean = gpt.evaluateUploadSettleState({
    expectedCount: 3,
    beforeSnap,
    curSnap: snapLoaded,
    beforeNetCompleted: 0,
    curNet: { inFlightCount: 0, completedCount: 3 },
    hardSpinners: 0,
    softSpinners: 0,
    beforeFormHeight: 110,
  });
  assert.strictEqual(settleClean.ready, true);
  assert.strictEqual(settleClean.immediate, true);
  assert.strictEqual(settleClean.reason, "all_concrete_clean");

  const settleWithStrayOverlay = gpt.evaluateUploadSettleState({
    expectedCount: 3,
    beforeSnap,
    curSnap: Object.assign({}, snapLoaded, { skeletonTiles: 3, sendBtnReady: true }),
    beforeNetCompleted: 0,
    curNet: { inFlightCount: 0, completedCount: 3 },
    hardSpinners: 0,
    softSpinners: 2,
    beforeFormHeight: 110,
  });
  assert.strictEqual(settleWithStrayOverlay.ready, true, "3/3 concrete + sendBtnReady + net idle MUST settle immediately instead of stalling 100s!");
  assert.strictEqual(settleWithStrayOverlay.immediate, true);
  assert.strictEqual(settleWithStrayOverlay.reason, "all_concrete_send_ready");

  // 22c: MUST STILL WAIT when 1 image is genuinely uploading (netInFlight > 0 OR hardSpinners > 0 OR only 2/3 concrete with grey skeleton)
  const waitInFlight = gpt.evaluateUploadSettleState({
    expectedCount: 3,
    beforeSnap,
    curSnap: snapLoaded,
    beforeNetCompleted: 0,
    curNet: { inFlightCount: 1, completedCount: 2 },
    hardSpinners: 0,
    softSpinners: 0,
    beforeFormHeight: 110,
  });
  assert.strictEqual(waitInFlight.ready, false);
  assert.strictEqual(waitInFlight.reason, "net_in_flight");

  const waitPartialGrey = gpt.evaluateUploadSettleState({
    expectedCount: 3,
    beforeSnap,
    curSnap: Object.assign({}, snapLoaded, { previewImgs: 2, skeletonTiles: 1, sendBtnReady: false }),
    beforeNetCompleted: 0,
    curNet: { inFlightCount: 0, completedCount: 2 },
    hardSpinners: 0,
    softSpinners: 0,
    beforeFormHeight: 110,
  });
  assert.strictEqual(waitPartialGrey.ready, false);
  assert.strictEqual(waitPartialGrey.reason, "skeleton_tiles");
}

// 23. v1.9.11 Fix false dirty new-chat state after Task #1 on clean https://chatgpt.com/ home page
{
  // 23a: Hidden cached previous-turn DOM + 20x20 retina oaistatic starter icons in <main> MUST be treated as clean!
  const hiddenPrevUser = { tagName: "ARTICLE", hidden: true, style: { display: "none" }, getBoundingClientRect: () => ({ width: 0, height: 0 }) };
  const hiddenPrevAsst = { tagName: "ARTICLE", style: { display: "none" }, getBoundingClientRect: () => ({ width: 0, height: 0 }) };
  const starterIconImg = {
    tagName: "IMG",
    src: "https://cdn.oaistatic.com/assets/starter_toolbox_2x.png",
    alt: "",
    naturalWidth: 96,
    naturalHeight: 96,
    width: 20,
    height: 20,
    complete: true,
    getBoundingClientRect: () => ({ width: 20, height: 20 }),
    closest: (sel) => (sel.includes("button") ? { tagName: "BUTTON" } : null),
  };
  const standaloneSmallIconImg = {
    tagName: "IMG",
    src: "https://cdn.oaistatic.com/assets/home_badge.png",
    alt: "",
    naturalWidth: 128,
    naturalHeight: 128,
    complete: true,
    getBoundingClientRect: () => ({ width: 24, height: 24 }),
    closest: () => null,
  };
  const hiddenOldGenImg = {
    tagName: "IMG",
    src: "https://chatgpt.com/backend-api/estuary/content?id=file_hidden_old_1234",
    alt: "Generated image",
    naturalWidth: 1024,
    naturalHeight: 1024,
    complete: true,
    hidden: true,
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
    closest: () => null,
  };
  const homeDocAfterTask1 = {
    body: { innerText: "Luciana, 我能帮你做些什么？" },
    querySelectorAll(sel) {
      if (sel.includes("user-message-bubble")) return [hiddenPrevUser];
      if (sel.includes('conversation-role="assistant"')) return [hiddenPrevAsst];
      if (sel.includes("generated-image-gallery")) return [starterIconImg, standaloneSmallIconImg, hiddenOldGenImg];
      return [];
    },
  };
  const stHomeClean = gpt.isCleanNewChatState(homeDocAfterTask1, "/", "/c/6b17c39b-old");
  assert.strictEqual(stHomeClean.clean, true, `Clean chatgpt.com/ home with hidden prev DOM & starter icons MUST be clean, got: ${JSON.stringify(stHomeClean)}`);
  assert.strictEqual(stHomeClean.userCount, 0);
  assert.strictEqual(stHomeClean.assistantCount, 0);
  assert.strictEqual(stHomeClean.genImgCount, 0);

  // 23b: Empty composer-attachments wrapper + add-attachment button + Think tool pill MUST NOT trigger hasComposerAttachments!
  const emptyAttachWrapper = {
    tagName: "DIV",
    innerText: "",
    getAttribute: (k) => (k === "data-testid" ? "composer-attachments" : null),
    querySelector: () => null,
    getBoundingClientRect: () => ({ width: 500, height: 0 }),
    closest: () => null,
  };
  const addAttachBtn = {
    tagName: "BUTTON",
    innerText: "",
    getAttribute: (k) => (k === "data-testid" ? "composer-attachment-button" : (k === "aria-label" ? "添加附件" : null)),
    getBoundingClientRect: () => ({ width: 32, height: 32 }),
    closest: () => null,
  };
  const thinkPillRemoveBtn = {
    tagName: "BUTTON",
    innerText: "思考",
    getAttribute: (k) => (k === "aria-label" ? "移除思考" : null),
    getBoundingClientRect: () => ({ width: 64, height: 28 }),
    closest: (sel) => (sel === "[data-pill]" ? { tagName: "DIV" } : null),
  };
  const cleanForm = {
    getBoundingClientRect: () => ({ top: 400, bottom: 510, width: 520, height: 110 }),
    querySelectorAll: (sel) => {
      if (sel === "button") return [addAttachBtn, thinkPillRemoveBtn];
      return [];
    },
    querySelector: () => null,
  };
  const cleanComposer = {
    tagName: "DIV",
    innerText: "",
    getBoundingClientRect: () => ({ top: 420, bottom: 480, left: 200, right: 700, width: 500, height: 60 }),
    closest: () => cleanForm,
  };
  const cleanHomeAttDoc = {
    querySelector: (sel) => (sel.includes("prompt-textarea") ? cleanComposer : (sel === "form" ? cleanForm : null)),
    querySelectorAll: (sel) => {
      if (sel.includes("data-composer-attachments") && sel.includes("file-tile")) return [emptyAttachWrapper, addAttachBtn];
      return [];
    },
  };
  const snapCleanHome = gpt.snapshotComposerAttachments(cleanHomeAttDoc);
  assert.strictEqual(snapCleanHome.chips, 0, "Empty attachment wrapper & add-attachment button must NOT count as chips!");
  assert.strictEqual(snapCleanHome.removeBtns, 0, "Think tool pill button must NOT count as attachment removeBtn!");
  assert.strictEqual(snapCleanHome.previewImgs, 0);
  assert.strictEqual(snapCleanHome.skeletonTiles, 0);

  // 23c: Genuine visible old generated image on "/" MUST STILL be rejected to protect anti-mixing!
  const visibleOldGenImg = {
    tagName: "IMG",
    src: "https://chatgpt.com/backend-api/estuary/content?id=file_real_visible_9999",
    alt: "Generated image",
    naturalWidth: 1024,
    naturalHeight: 1536,
    complete: true,
    getBoundingClientRect: () => ({ width: 320, height: 480 }),
    closest: () => null,
  };
  const dirtyHomeDoc = {
    body: { innerText: "" },
    querySelectorAll: (sel) => (sel.includes("generated-image-gallery") ? [visibleOldGenImg] : []),
  };
  const stDirty = gpt.isCleanNewChatState(dirtyHomeDoc, "/", "/c/old");
  assert.strictEqual(stDirty.clean, false, "Visible leftover generated image must STILL block clean new-chat!");
  assert.ok(stDirty.genImgCount >= 1);
}

// 24. v1.9.12 Fix Task 2/3 silent upload failure (reject bare input_consumed, prefer visible composer/form, block 0/N partial_stable_settle)
{
  const beforeSnap0 = { previewImgs: 0, bgThumbs: 0, removeBtns: 0, chips: 0, skeletonTiles: 0, formHeight: 110, sendBtnReady: false };

  // 24a: Bare input_consumed without any DOM/network/spinner/height MUST NOT accept channel (must allow fallback to paste_composer/drop/CDP!)
  assert.deepStrictEqual(
    gpt.detectUploadChannelAccepted(
      { snap: beforeSnap0, spinners: 0, netStarted: 0, formHeight: 110, sendBtnReady: false },
      beforeSnap0,
      { startedCount: 0 },
      0,
      true
    ),
    { accepted: false, reason: "" }
  );

  // 24b: evaluateUploadSettleState MUST NOT pass partial_stable_settle with 0/2 visible attachments even if netCompletedDelta > 0!
  const zeroDomWithNet = gpt.evaluateUploadSettleState({
    expectedCount: 2,
    beforeSnap: beforeSnap0,
    curSnap: beforeSnap0,
    beforeNetCompleted: 0,
    curNet: { inFlightCount: 0, completedCount: 2 },
    hardSpinners: 0,
    softSpinners: 0,
    beforeFormHeight: 110,
  });
  assert.strictEqual(zeroDomWithNet.ready, false, "0/2 DOM attachments with no height expansion MUST NOT settle as ready!");

  // 24c: findVisibleComposer & rankFileInputs MUST prefer visible new-chat <form> over hidden stale SPA <form>!
  const hiddenForm = { style: { display: "none" }, getBoundingClientRect: () => ({ width: 0, height: 0 }) };
  const visibleForm = { style: { display: "block" }, getBoundingClientRect: () => ({ width: 520, height: 110 }) };
  const staleComposer = {
    tagName: "DIV",
    style: { display: "none" },
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
    closest: (s) => (s === "form" ? hiddenForm : null),
  };
  const liveComposer = {
    tagName: "DIV",
    style: { display: "block" },
    getBoundingClientRect: () => ({ width: 500, height: 60 }),
    closest: (s) => (s === "form" ? visibleForm : null),
  };
  const staleInput = {
    tagName: "INPUT",
    multiple: true,
    accept: "",
    isConnected: true,
    hasAttribute: () => false,
    closest: (s) => (s === "form" ? hiddenForm : null),
  };
  const liveInput = {
    tagName: "INPUT",
    multiple: true,
    accept: "",
    isConnected: true,
    hasAttribute: () => false,
    closest: (s) => (s === "form" ? visibleForm : null),
  };
  const spaDualDoc = {
    querySelector: (sel) => (sel.includes("prompt-textarea") ? staleComposer : (sel === "form" ? hiddenForm : null)),
    querySelectorAll: (sel) => {
      if (sel.includes("prompt-textarea")) return [staleComposer, liveComposer];
      if (sel === 'input[type="file"]') return [staleInput, liveInput];
      if (sel === "form") return [hiddenForm, visibleForm];
      return [];
    },
  };
  assert.strictEqual(gpt.findVisibleComposer(spaDualDoc), liveComposer, "findVisibleComposer must skip hidden SPA composer!");
  const ranked = gpt.rankFileInputs(spaDualDoc);
  assert.strictEqual(ranked[0], liveInput, "rankFileInputs must pick live visible form's file input ahead of hidden stale SPA input!");
}

// 25. v2.0.22 Fix premature send confirmation before prompt fill + scoped loading/stop detection + unconfirmed send bailout
{
  // 25a: Before submitting (hasSubmitted=false), empty composer + loading/stop MUST NEVER falsely confirm send!
  assert.strictEqual(
    gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: false, loading: true, composerEmpty: true, hasSubmitted: false, hadPromptBeforeSubmit: false }),
    false,
    "Must NEVER confirm send before fill/submit even when composer is empty and a loading spinner exists!"
  );
  assert.strictEqual(
    gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: true, loading: true, composerEmpty: true, hasSubmitted: false }),
    false,
    "Must NEVER confirm send when hasSubmitted=false!"
  );
  assert.strictEqual(
    gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: false, loading: true, composerEmpty: true, hasSubmitted: true, hadPromptBeforeSubmit: false }),
    false,
    "Must NEVER treat empty composer + loading as sent if prompt was never filled before submit!"
  );
  assert.strictEqual(
    gpt.isSendConfirmed({ userCount: 0, usersBefore: 0, stopVisible: false, loading: true, composerEmpty: true, hasSubmitted: true, hadPromptBeforeSubmit: true }),
    true,
    "After filling & submitting, loading + cleared composer confirms send."
  );

  // 25b: Sidebar/header/form/attachment loading nodes MUST be ignored; main chat generation loading MUST match
  const mkVisNode = (closestHit) => ({
    disabled: false,
    getAttribute: () => null,
    getBoundingClientRect: () => ({ width: 80, height: 24 }),
    closest: (sel) => (closestHit && sel.includes(closestHit) ? {} : null),
  });
  assert.strictEqual(gpt.isMainChatLoadingNode(mkVisNode("nav")), false, "Sidebar <nav> loading skeleton must be ignored");
  assert.strictEqual(gpt.isMainChatLoadingNode(mkVisNode("aside")), false, "Sidebar <aside> loading skeleton must be ignored");
  assert.strictEqual(gpt.isMainChatLoadingNode(mkVisNode("form")), false, "Composer <form> residual progressbar must be ignored");
  assert.strictEqual(gpt.isMainChatLoadingNode(mkVisNode("#flowcue-gpt-panel")), false, "FlowCue panel must be ignored");
  assert.strictEqual(gpt.isMainChatLoadingNode(mkVisNode(null)), true, "Main conversation loading board must be detected");

  // 25c: Stop button in sidebar/dialog/panel ignored; real stop button inside composer <form> accepted
  assert.strictEqual(gpt.isMainChatStopButton(mkVisNode("nav")), false, "Sidebar stop/cancel button must be ignored");
  assert.strictEqual(gpt.isMainChatStopButton(mkVisNode('[role="dialog"]')), false, "Modal dialog cancel button must be ignored");
  assert.strictEqual(gpt.isMainChatStopButton(mkVisNode("form")), true, "Composer <form> real stop button must be detected");

  // 25d: shouldBailUnconfirmedSend catches ghost-send at >=25s without waiting 300s
  const ghostTurn = { hasOwnUserBubble: false, assistantsCount: 0, loading: false, stopVisible: false, hasPendingImg: false, generatingText: false, hasImageCard: false, images: [] };
  assert.strictEqual(gpt.shouldBailUnconfirmedSend(ghostTurn, { elapsedSinceSendMs: 10000, composerHasUnsentContent: true, sendBtnVisible: true }), false);
  assert.strictEqual(gpt.shouldBailUnconfirmedSend(ghostTurn, { elapsedSinceSendMs: 26000, composerHasUnsentContent: true, sendBtnVisible: true }), true);
  assert.strictEqual(gpt.shouldBailUnconfirmedSend({ ...ghostTurn, hasOwnUserBubble: true }, { elapsedSinceSendMs: 40000, composerHasUnsentContent: true, sendBtnVisible: true }), false);
  assert.strictEqual(gpt.shouldBailUnconfirmedSend({ ...ghostTurn, stopVisible: true }, { elapsedSinceSendMs: 40000, composerHasUnsentContent: true, sendBtnVisible: true }), false);
}

// 26. v2.0.23 Fix Tailwind v4 [class*="user-message"] false exclusion on thread scroll root & out-of-turn gallery detection
{
  assert.strictEqual(gpt.GPT_SCRIPT_VERSION, "2.1.47");

  // 26a: Outer thread scroll container carrying Tailwind v4 `has-[.user-message...]` MUST NOT reject generated images!
  const tailwindScrollRoot = {
    tagName: "DIV",
    className: "group/thread-scroll-layout [--thread-composer-disclaimer-visibility:initial] has-[.user-message]:pb-4",
  };
  const galleryWrap = {
    tagName: "BUTTON",
    getAttribute: (k) => (k === "data-testid" ? "generated-image-preview" : (k === "aria-label" ? "已生成图像 1" : null)),
    getBoundingClientRect: () => ({ width: 400, height: 711 }),
    closest: (sel) => (sel.includes('[class*="user-message"]') ? tailwindScrollRoot : null),
  };
  const visibleBlobImg = {
    tagName: "IMG",
    alt: "已生成图像 1",
    className: "FMuoxhni block h-full rounded-[inherit] image-transparency-backdrop w-auto object-contain",
    src: "blob:https://chatgpt.com/d129f91c-ca0e-4266-bccb-d54f751f6720",
    currentSrc: "blob:https://chatgpt.com/d129f91c-ca0e-4266-bccb-d54f751f6720",
    naturalWidth: 941,
    naturalHeight: 1672,
    complete: true,
    getBoundingClientRect: () => ({ width: 400, height: 711 }),
    closest: (sel) => {
      if (sel.includes('[class*="user-message"]')) return tailwindScrollRoot;
      if (sel.includes("generated-image-preview") || sel.includes("generated-image-gallery")) return galleryWrap;
      if (sel.includes("button")) return galleryWrap;
      // Intentionally NOT inside ASSISTANT_TURN_SEL (matches Dec 2026 live ChatGPT DOM)
      return null;
    },
  };
  const hiddenZeroBlobImg = {
    tagName: "IMG",
    alt: "已生成图像 1",
    src: "blob:https://chatgpt.com/dfb5e80f-b532-4ae5-9c04-4978245f4dcc",
    currentSrc: "blob:https://chatgpt.com/dfb5e80f-b532-4ae5-9c04-4978245f4dcc",
    naturalWidth: 1254,
    naturalHeight: 1254,
    complete: true,
    getBoundingClientRect: () => ({ width: 0, height: 0 }),
    closest: (sel) => {
      if (sel.includes('[class*="user-message"]')) return tailwindScrollRoot;
      if (sel.includes("generated-image-preview")) return galleryWrap;
      return null;
    },
  };
  // Genuine user-uploaded image inside [data-message-author-role="user"] MUST STILL be rejected!
  const userUploadedImg = {
    tagName: "IMG",
    alt: "用户上传图",
    src: "blob:https://chatgpt.com/user-ref-upload-0001",
    naturalWidth: 800,
    naturalHeight: 800,
    complete: true,
    getBoundingClientRect: () => ({ width: 120, height: 120 }),
    closest: (sel) => (sel.includes('data-message-author-role="user"') ? { tagName: "DIV" } : null),
  };
  // Gallery image whose alt contains "iconic" or wrapper aria-label contains "reference" MUST NOT be dropped!
  const galleryIconicImg = {
    tagName: "IMG",
    alt: "Generated image: iconic brand new courtyard",
    className: "w-full group/icon",
    src: "blob:https://chatgpt.com/iconic-1234",
    naturalWidth: 1024,
    naturalHeight: 1024,
    complete: true,
    getBoundingClientRect: () => ({ width: 320, height: 320 }),
    closest: (sel) => {
      if (sel.includes("generated-image-preview")) return galleryWrap;
      if (sel.includes('aria-label*="reference"')) return { tagName: "DIV" };
      return null;
    },
  };

  const uTurn = { id: "u_tw", innerText: "Andalusian courtyard restored walnut door" };
  const aTurn = { id: "a_tw", innerText: "图片生成成功\n已按 9:16 竖版比例生成", querySelector: () => null, querySelectorAll: () => [] };
  const domOrder = [uTurn, galleryWrap, hiddenZeroBlobImg, visibleBlobImg, aTurn];
  uTurn.compareDocumentPosition = (el) => (domOrder.indexOf(el) > domOrder.indexOf(uTurn) ? 4 : 2);
  const twDoc = {
    body: { innerText: aTurn.innerText },
    querySelectorAll: (sel) => {
      if (sel === '[data-testid="generated-image-gallery"], [data-testid="generated-image-preview"]') return [galleryWrap];
      if (sel.includes("generated-image-gallery")) return [hiddenZeroBlobImg, visibleBlobImg];
      if (sel.includes("user-message-bubble")) return [uTurn];
      if (sel.includes('conversation-role="assistant"')) return [aTurn];
      return [];
    },
  };

  assert.strictEqual(gpt.isLikelyGeneratedImg(visibleBlobImg, twDoc, 128), true, "Visible 941x1672 blob preview inside Tailwind has-[.user-message] root MUST match!");
  assert.strictEqual(gpt.isLikelyGeneratedImg(hiddenZeroBlobImg, twDoc, 128), false, "Hidden 0x0 duplicate preview MUST stay excluded!");
  assert.strictEqual(gpt.isLikelyGeneratedImg(userUploadedImg, twDoc, 128), false, "User-uploaded image inside data-message-author-role=user MUST stay excluded!");
  assert.strictEqual(gpt.isLikelyGeneratedImg(galleryIconicImg, twDoc, 128), true, "Gallery image with 'iconic'/'reference' text MUST NOT be falsely dropped!");

  const stTw = gpt.inspectTurnState(twDoc, 0, 128, 0);
  assert.strictEqual(stTw.images.length, 1, "inspectTurnState MUST capture the 1 visible blob image even when outside ASSISTANT_TURN_SEL!");
  assert.strictEqual(stTw.images[0], visibleBlobImg);
  assert.strictEqual(stTw.hasImageCard, true, "hasImageCard MUST be true when visible generated-image-preview sits outside ASSISTANT_TURN_SEL!");

  // 26b: Shared download endpoints must NOT emit colliding path: keys
  const dlKeys = gpt.extractImageIdentityKeys("https://chatgpt.com/backend-api/files/download?id=file_aaaa1111bbbb");
  assert.strictEqual(dlKeys.some((k) => k.startsWith("path:")), false, "Shared /backend-api/files/download endpoint must not create shared path: key!");
}

// 27. v2.0.24 False-positive quota_exceeded hardening, visibility filtering & evaluateQuotaDecision
{
  // 27a: Cross-line / cross-sentence / upsell / non-exhausted false positives MUST return ""
  const falsePositives = [
    "图片生成成功\n" + "x".repeat(500) + "\n升级订阅获得更高上限",
    "升级到 Plus 解锁更多图片和文件额度",
    "Upgrade to Plus for higher image limits",
    "图片生成成功\n避免画面元素过多",
    "图片生成成功\nmaximum detail, limited edition, unlimited images",
    "图片生成成功\n稍后再试",
    "请于 14:30 提交报告",
    "重置时间：每天 00:00",
    "尚未达到图片生成上限",
    "11:13 前还可生成 2 张图像",
    "生成图像受限",
    "已按 9:16 竖版生成，保留海滩场景、人物服装、蓝色刺绣横幅及葡萄牙语文字。",
    // ChatGPT Free non-blocking text-model fallback banners (same line & split across lines)
    "你已达到 GPT-5 的免费使用上限。回复将使用另一个模型，直到 23:30。",
    "你已达到 GPT-4o 的免费套餐上限\n回复将使用另一个模型，直到 23:30",
    "You've reached your Free plan limit for GPT-4o. Responses will use another model until 11:30 PM.",
    "You've reached your limit for o3.\nResponses will use another model until 10:00 PM.",
    "已达到深度思考的使用上限",
  ];
  for (const fp of falsePositives) {
    assert.strictEqual(gpt.detectQuotaExceeded(fp), "", `Expected NO quota match for: ${JSON.stringify(fp.slice(0, 80))}`);
  }

  // 27b: Mixed model-fallback + real image quota on separate line MUST still trigger
  const mixedFallback = "你已达到 GPT-5 的免费使用上限。\n回复将使用另一个模型。\n你已达到图像生成上限";
  const mixedHit = gpt.detectQuotaExceededWithMatch(mixedFallback);
  assert.ok(mixedHit && mixedHit.rule === "explicit_zh_quota", `Expected explicit_zh_quota on mixed fallback, got: ${JSON.stringify(mixedHit)}`);
  assert.ok(gpt.detectQuotaExceeded(mixedFallback));

  // 27c: Genuine quota messages MUST still trigger with expected rules and snippets
  const truePositives = [
    ["您已达到生成图片的上限，请于 14:30 后再试", "quota_reset"],
    ["Image generation limit resets in 3 hours", "quota_reset"],
    ["抱歉，当前账号没有配额了", "explicit_zh_quota"],
    ["配额已用完，无法继续生成", "explicit_zh_quota"],
    ["You've reached your limit. No quota remaining.", "explicit_en_quota"],
    ["You've reached your image creation limit. I cannot generate more images right now.", "explicit_image_quota"],
    ["11:13 前还可生成 0 张图像", "zero_image_quota"],
    ["图片生成次数已满", "explicit_image_quota"],
    ["You've reached the maximum number of images you can generate", "explicit_image_quota"],
    ["你已达到图像生成上限，升级获得更高额度", "explicit_zh_quota"],
  ];
  for (const [msg, expectedRule] of truePositives) {
    const m = gpt.detectQuotaExceededWithMatch(msg);
    assert.ok(m, `Expected quota match for: ${msg}`);
    assert.strictEqual(m.rule, expectedRule, `Expected rule ${expectedRule} for "${msg}", got ${m.rule}`);
    assert.ok(m.snippet && m.snippet.length > 0, `Expected non-empty snippet for: ${msg}`);
    assert.ok(gpt.detectQuotaExceeded(msg), `detectQuotaExceeded must remain truthy for: ${msg}`);
  }

  // 27d: getNonComposerAlertText filtering (hidden/aria-hidden/sr-only/visually-hidden/template/grammarly/sidebar/header/footer/assistant-turn)
  const mkTextNode = (val) => ({ nodeType: 3, nodeValue: val });
  const mkDomNode = (tagName, { attrs = {}, className = "", hidden = false, style = null, children = [] } = {}) => ({
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    className,
    hidden,
    style,
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    childNodes: children,
  });

  const skipBySelector = {
    sidebar: mkDomNode("DIV", { attrs: { "data-testid": "sidebar" }, children: [mkTextNode("SKIP_SIDEBAR_生成图像受限")] }),
    header: mkDomNode("HEADER", { children: [mkTextNode("SKIP_HEADER")] }),
    footer: mkDomNode("FOOTER", { children: [mkTextNode("SKIP_FOOTER")] }),
    assistant: mkDomNode("ARTICLE", { attrs: { "data-turn": "assistant" }, children: [mkTextNode("SKIP_ASSISTANT_配额已用完")] }),
  };
  const visibleBanner = mkDomNode("DIV", { className: "not-sr-only", children: [mkTextNode("VISIBLE_NOT_SR_ONLY_ALERT")] });
  const displayContentsWrap = mkDomNode("DIV", {
    style: { display: "contents" },
    children: [mkTextNode("VISIBLE_DISPLAY_CONTENTS")],
  });
  const filterDoc = {
    body: mkDomNode("BODY", {
      children: [
        skipBySelector.sidebar,
        skipBySelector.header,
        skipBySelector.footer,
        skipBySelector.assistant,
        mkDomNode("DIV", { hidden: true, children: [mkTextNode("SKIP_HIDDEN_PROP")] }),
        mkDomNode("DIV", { attrs: { hidden: "" }, children: [mkTextNode("SKIP_HIDDEN_ATTR")] }),
        mkDomNode("DIV", { attrs: { "aria-hidden": "true" }, children: [mkTextNode("SKIP_ARIA_HIDDEN")] }),
        mkDomNode("DIV", { className: "sr-only", children: [mkTextNode("SKIP_SR_ONLY")] }),
        mkDomNode("DIV", { className: "foo visually-hidden bar", children: [mkTextNode("SKIP_VISUALLY_HIDDEN")] }),
        mkDomNode("DIV", { style: { display: "none" }, children: [mkTextNode("SKIP_DISPLAY_NONE")] }),
        mkDomNode("TEMPLATE", { children: [mkTextNode("SKIP_TEMPLATE")] }),
        mkDomNode("GRAMMARLY-DESKTOP-INTEGRATION", { children: [mkTextNode("SKIP_GRAMMARLY")] }),
        visibleBanner,
        displayContentsWrap,
      ],
    }),
    querySelectorAll: (sel) => {
      const out = [];
      if (sel.includes("sidebar")) out.push(skipBySelector.sidebar);
      if (sel.includes("header")) out.push(skipBySelector.header);
      if (sel.includes("footer")) out.push(skipBySelector.footer);
      if (sel.includes('data-turn="assistant"')) out.push(skipBySelector.assistant);
      return out;
    },
  };
  const filteredAlert = gpt.getNonComposerAlertText(filterDoc);
  for (const forbidden of [
    "SKIP_SIDEBAR", "SKIP_HEADER", "SKIP_FOOTER", "SKIP_ASSISTANT",
    "SKIP_HIDDEN_PROP", "SKIP_HIDDEN_ATTR", "SKIP_ARIA_HIDDEN",
    "SKIP_SR_ONLY", "SKIP_VISUALLY_HIDDEN", "SKIP_DISPLAY_NONE",
    "SKIP_TEMPLATE", "SKIP_GRAMMARLY",
  ]) {
    assert.ok(!filteredAlert.includes(forbidden), `getNonComposerAlertText must exclude ${forbidden}, got: ${filteredAlert}`);
  }
  assert.ok(filteredAlert.includes("VISIBLE_NOT_SR_ONLY_ALERT"), `not-sr-only must be preserved, got: ${filteredAlert}`);
  assert.ok(filteredAlert.includes("VISIBLE_DISPLAY_CONTENTS"), `display:contents wrapper without rect must be preserved, got: ${filteredAlert}`);

  // Error inside getNonComposerAlertText must return "" instead of leaking raw body.innerText
  const throwingDoc = {
    body: { innerText: "RAW_SECRET_PROMPT 配额已用完" },
    querySelectorAll: () => { throw new Error("selector error"); },
  };
  assert.strictEqual(gpt.getNonComposerAlertText(throwingDoc), "");

  // getExplicitAlertBannerText still captures visible [role="alert"] inside assistant turn, but skips aside/sidebar
  const alertInAssistant = {
    innerText: "你已达到图像生成上限",
    closest: (sel) => (sel.includes('data-turn="assistant"') ? {} : null),
  };
  const alertInAside = {
    innerText: "SIDEBAR_ALERT_配额已用完",
    closest: (sel) => (sel.includes("aside") ? {} : null),
  };
  const explicitDoc = {
    querySelectorAll: () => [alertInAssistant, alertInAside],
  };
  const explicitTxt = gpt.getExplicitAlertBannerText(explicitDoc);
  assert.ok(explicitTxt.includes("你已达到图像生成上限"), "Visible alert inside assistant turn must still be captured!");
  assert.ok(!explicitTxt.includes("SIDEBAR_ALERT"), "Alert inside aside must be skipped!");

  // 27e: evaluateQuotaDecision protections
  const explicitZero = { explicitAlertText: "11:13 前还可生成 0 张图像" };
  const explicitAttach = { explicitAlertText: "你已达到文件附件数量限制" };
  const pageQuota = { pageAlertText: "您已达到生成图片的上限，请于 14:30 后再试" };
  const replyQuota = { replyText: "配额已用完，无法继续生成" };

  // Never abort when image progress exists — even on explicit alert
  for (const tState of [
    { images: [{ src: "blob:x" }] },
    { hasPendingImg: true },
    { hasImageCard: true },
    { imageCreatedText: true },
  ]) {
    assert.strictEqual(gpt.evaluateQuotaDecision(tState, explicitZero, { consecutiveHits: 5 }).action, "ignore_has_image");
    assert.strictEqual(gpt.evaluateQuotaDecision(tState, explicitAttach, { consecutiveHits: 5 }).action, "ignore_has_image");
  }

  // Ignore non-explicit quota text while busy
  for (const busyState of [
    { loading: true },
    { stopVisible: true },
    { generatingText: true },
  ]) {
    assert.strictEqual(gpt.evaluateQuotaDecision(busyState, replyQuota, { consecutiveHits: 5 }).action, "ignore_busy");
    assert.strictEqual(gpt.evaluateQuotaDecision(busyState, pageQuota, { consecutiveHits: 5 }).action, "ignore_busy");
    // Explicit alert banner halts immediately even when busy (if no image progress)
    assert.strictEqual(gpt.evaluateQuotaDecision(busyState, explicitZero, { consecutiveHits: 1 }).action, "halt");
  }

  // Non-busy, no image progress: replyText / pageAlertText require hasActionBar or consecutiveHits >= 2
  assert.strictEqual(gpt.evaluateQuotaDecision({ hasActionBar: false }, replyQuota, { consecutiveHits: 1 }).action, "confirm_wait");
  assert.strictEqual(gpt.evaluateQuotaDecision({ hasActionBar: true }, replyQuota, { consecutiveHits: 1 }).action, "halt");
  assert.strictEqual(gpt.evaluateQuotaDecision({ hasActionBar: false }, replyQuota, { consecutiveHits: 2 }).action, "halt");
  assert.strictEqual(gpt.evaluateQuotaDecision({ hasActionBar: false }, pageQuota, { consecutiveHits: 1 }).action, "confirm_wait");
  assert.strictEqual(gpt.evaluateQuotaDecision({ hasActionBar: false }, pageQuota, { consecutiveHits: 2 }).action, "halt");

  // No quota match -> none
  assert.strictEqual(gpt.evaluateQuotaDecision({}, { replyText: "图片生成成功" }, { consecutiveHits: 1 }).action, "none");
}

// 28. v2.1.47 Feedback-driven quota detection (reset time parsing + 24h default fallback + upgrade feedback)
{
  const nowRef = new Date(2026, 11, 23, 10, 0, 0); // 2026-12-23 10:00:00
  const nowSec = Math.round(nowRef.getTime() / 1000);

  // 28a: Relative duration (CN & EN)
  const relZh = gpt.extractQuotaResetInfo("您的账号额度不够用，请升级或在 3 小时 20 分钟后重试", nowRef);
  assert.ok(relZh && relZh.cooldownHours >= 3.3 && relZh.cooldownHours <= 3.5, `Expected ~3.42h, got ${JSON.stringify(relZh)}`);
  assert.strictEqual(relZh.resetTime, "13:20");

  const relEn = gpt.extractQuotaResetInfo("You've hit the free plan limit for image generation. Try again in 5 hours.", nowRef);
  assert.ok(relEn && relEn.cooldownHours >= 5.0 && relEn.cooldownHours <= 5.2, `Expected ~5.08h, got ${JSON.stringify(relEn)}`);
  assert.strictEqual(relEn.resetTime, "15:00");

  // 28b: Tomorrow + clock (CN & EN)
  const tomZh = gpt.extractQuotaResetInfo("额度不够用了，请升级，明天 09:30 后可继续生成", nowRef);
  assert.ok(tomZh && tomZh.resetTime === "12月24日 09:30", `Expected 12月24日 09:30, got ${JSON.stringify(tomZh)}`);
  assert.ok(tomZh.cooldownHours >= 23.5 && tomZh.cooldownHours <= 23.7);

  const tomEn = gpt.extractQuotaResetInfo("Image generation limit reached. Please upgrade or try again tomorrow at 8:15 AM.", nowRef);
  assert.ok(tomEn && tomEn.resetTime === "12月24日 08:15", `Expected 12月24日 08:15, got ${JSON.stringify(tomEn)}`);

  // 28c: Feedback with NO explicit reset time -> MUST default to 24h from now & keep exact feedback text
  const hitNoTime = gpt.matchQuotaAcrossSources({
    assistantReplyText: "当前账号额度不够用，请升级到 Plus 以继续生成图像。",
    nowDate: nowRef,
  });
  assert.ok(hitNoTime && hitNoTime.reason === "quota_exceeded", `Expected quota_exceeded, got ${JSON.stringify(hitNoTime)}`);
  assert.strictEqual(hitNoTime.cooldownHours, 24);
  assert.strictEqual(hitNoTime.cooldownUntilTs, nowSec + 24 * 3600);
  assert.ok(hitNoTime.message.includes("额度不够用") && hitNoTime.message.includes("24"), hitNoTime.message);

  // 28d: Feedback WITH explicit reset time -> parses reset time instead of 24h fallback
  const hitWithTime = gpt.matchQuotaAcrossSources({
    assistantReplyText: "您已达到免费套餐图像生成上限，请升级，或在 14:30 后再试。",
    nowDate: nowRef,
  });
  assert.ok(hitWithTime && hitWithTime.reason === "quota_exceeded");
  assert.strictEqual(hitWithTime.resetTime, "14:30");
  assert.ok(hitWithTime.cooldownHours >= 4.5 && hitWithTime.cooldownHours <= 4.7, `Expected ~4.58h, got ${hitWithTime.cooldownHours}`);

  // 28e: English hit free plan limit with no time -> 24h fallback
  const hitEnNoTime = gpt.matchQuotaAcrossSources({
    explicitAlertText: "You've hit the free plan limit for image creation. Please upgrade to Plus.",
    nowDate: nowRef,
  });
  assert.ok(hitEnNoTime && hitEnNoTime.reason === "quota_exceeded");
  assert.strictEqual(hitEnNoTime.cooldownHours, 24);
  assert.strictEqual(hitEnNoTime.cooldownUntilTs, nowSec + 24 * 3600);

  // 28f: False-positive guard — marketing upsell & safety guardrail must STILL NOT trigger quota!
  assert.strictEqual(gpt.matchQuotaAcrossSources({ pageAlertText: "升级订阅解锁更多图像生成额度", nowDate: nowRef }), null);
  assert.strictEqual(gpt.matchQuotaAcrossSources({ assistantReplyText: "抱歉，生成的图片可能违反了我们的内容政策和安全防护限制，请修改提示词。", nowDate: nowRef }), null);
}

console.log("PASS - All ChatGPT DOM & detection helpers tests passed!");
