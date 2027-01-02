// tests/test_vids_image_upload_guard.js
// Verifies Google Vids image-upload readiness guard, force:true drag bypass,
// and strict pre-submit guard (never force-enabling Generate when requireImage is true).
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const uiPath = path.resolve(__dirname, "..", "extension", "injects", "ui.js");
const src = fs.readFileSync(uiPath, "utf8");

// 1. Static contract checks on ui.js
assert(
  src.includes('sendToExtension("nativeFileDrag", { paths: [localPath], x: pt.x, y: pt.y, force: true })'),
  "uploadSingleImageToVids must always pass force: true to nativeFileDrag"
);
assert(
  src.includes('res.dedup === true'),
  "uploadSingleImageToVids must reject dedup: true as not actually dragged"
);
assert(
  src.includes('fillVidsPromptAndSubmit(finalPrompt, { requireImage: taskNeedsImage })'),
  "runVidsBatch must pass { requireImage: taskNeedsImage } to fillVidsPromptAndSubmit"
);
assert(
  src.includes('VIDS_IMAGE_NOT_READY'),
  "ui.js must define and handle VIDS_IMAGE_NOT_READY error code"
);
assert(
  src.includes('getStableVidsDropTargetPoint'),
  "ui.js must stabilize drop coordinates before nativeFileDrag"
);

// Extract exact function definitions to execute them in a minimal DOM mock
function extractBlock(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  assert(s !== -1, `Start marker not found: ${startMarker}`);
  const e = src.indexOf(endMarker, s);
  assert(e !== -1, `End marker not found: ${endMarker}`);
  return src.slice(s, e);
}

const vidsGuardCode = extractBlock(
  "  function isVidsElTrulyVisible(el) {",
  "  function getVidsDropTargetPoint() {"
);
const submitCode = extractBlock(
  "  function makeVidsImageNotReadyError(message) {",
  "  const VIDS_QUOTA_EXHAUSTED_RE ="
);

function makeMockEl(opts = {}) {
  const classes = new Set(opts.classes || []);
  const attrs = Object.assign({}, opts.attrs || {});
  const el = {
    tagName: (opts.tagName || "DIV").toUpperCase(),
    offsetParent: opts.hidden ? null : {},
    disabled: !!opts.disabled,
    complete: opts.complete !== undefined ? opts.complete : true,
    naturalWidth: opts.naturalWidth !== undefined ? opts.naturalWidth : 720,
    naturalHeight: opts.naturalHeight !== undefined ? opts.naturalHeight : 1280,
    src: opts.src || "",
    textContent: opts.textContent || "",
    _style: Object.assign({ display: "block", visibility: "visible", opacity: "1" }, opts.style || {}),
    _rect: Object.assign({ left: 100, top: 100, width: 120, height: 120 }, opts.rect || {}),
    _queries: opts.queries || {},
    _queriesAll: opts.queriesAll || {},
    _closest: opts.closest || null,
    classList: {
      contains: (c) => classes.has(c),
      remove: (c) => classes.delete(c),
      add: (c) => classes.add(c),
    },
    getAttribute: (k) => (k in attrs ? attrs[k] : (k === "src" ? el.src : null)),
    setAttribute: (k, v) => { attrs[k] = String(v); },
    hasAttribute: (k) => k in attrs,
    removeAttribute: (k) => { delete attrs[k]; },
    getBoundingClientRect: () => el._rect,
    closest: () => el._closest,
    querySelector: (sel) => {
      for (const [k, v] of Object.entries(el._queries)) {
        if (sel.includes(k)) return v;
      }
      return null;
    },
    querySelectorAll: (sel) => {
      const out = [];
      for (const [k, arr] of Object.entries(el._queriesAll)) {
        if (sel.includes(k)) out.push(...arr);
      }
      return out;
    },
    focus: () => {},
    click: () => { el._clicked = true; },
    dispatchEvent: () => true,
  };
  return el;
}

function buildSandbox(scopeEl, editorEl, genBtnEl) {
  const ctx = {
    isStopRequested: false,
    console: { log: () => {}, warn: () => {}, error: () => {} },
    delay: async () => {},
    ensureVidsPromptBoxExpanded: async () => true,
    dismissVidsSettingsPopover: async () => {},
    simulateClick: (el) => { if (el && el.click) el.click(); },
    sendToExtension: async () => ({ ok: true }),
    window: {
      getSelection: () => ({ removeAllRanges: () => {}, addRange: () => {} }),
    },
    InputEvent: function () {},
    KeyboardEvent: function () {},
    Event: function () {},
    MouseEvent: function () {},
    getComputedStyle: (el) => el._style || { display: "block", visibility: "visible", opacity: "1" },
    document: {
      createRange: () => ({ selectNodeContents: () => {} }),
      execCommand: () => true,
      querySelector: (sel) => {
        if (sel.includes("collapsiblePromptBoxContainerWithTabs") && !sel.includes("Expanded")) return scopeEl;
        if (sel.includes("promptTextAreaPromptRichTextInputInternal") || sel.includes("ZeIRi")) return editorEl;
        if (sel.includes("collapsiblePromptBoxGenerateButton") && genBtnEl) return genBtnEl;
        if (sel.includes("collapsiblePromptBoxContainerWithTabsExpanded")) return null;
        return null;
      },
      querySelectorAll: () => [],
    },
  };
  vm.createContext(ctx);
  vm.runInContext(vidsGuardCode + "\n" + submitCode, ctx);
  return ctx;
}

function makeScope({ img = null, spinners = [], errors = [], removeBtn = null } = {}) {
  return makeMockEl({
    queries: {
      removeInputButtonButton: removeBtn,
      videoGenCreationViewFileInputsContainerV2: null,
    },
    queriesAll: {
      inputPreviewItemPreview: img ? [img] : [],
      progressbar: spinners,
      "docs-icon-warning-24": errors,
    },
  });
}

(async () => {
  // 2a. Missing image -> rejected
  let ctx = buildSandbox(makeScope({ img: null }), null, null);
  let st = ctx.inspectVidsImageUploadState();
  assert.strictEqual(st.hasElement, false);
  assert.strictEqual(st.ready, false);

  // 2b. Undecoded image (naturalWidth === 0) -> rejected
  let imgUndecoded = makeMockEl({ src: "blob:https://docs.google.com/abc123456", complete: false, naturalWidth: 0, naturalHeight: 0 });
  ctx = buildSandbox(makeScope({ img: imgUndecoded }), null, null);
  st = ctx.inspectVidsImageUploadState();
  assert.strictEqual(st.hasElement, true);
  assert.strictEqual(st.decoded, false);
  assert.strictEqual(st.ready, false);

  // 2c. Visible progressbar/spinner -> rejected
  let imgOk = makeMockEl({ src: "blob:https://docs.google.com/abc123456", complete: true, naturalWidth: 720, naturalHeight: 1280 });
  let spinner = makeMockEl({ rect: { width: 24, height: 24 } });
  ctx = buildSandbox(makeScope({ img: imgOk, spinners: [spinner] }), null, null);
  st = ctx.inspectVidsImageUploadState();
  assert.strictEqual(st.loading, true);
  assert.strictEqual(st.ready, false);

  // 2d. Low opacity (0.4 uploading fade) -> rejected
  let imgFaded = makeMockEl({ src: "blob:https://docs.google.com/abc123456", style: { display: "block", visibility: "visible", opacity: "0.4" } });
  ctx = buildSandbox(makeScope({ img: imgFaded }), null, null);
  st = ctx.inspectVidsImageUploadState();
  assert.strictEqual(st.ready, false);

  // 2e. Visible error indicator -> rejected
  let errEl = makeMockEl({ rect: { width: 24, height: 24 } });
  ctx = buildSandbox(makeScope({ img: imgOk, errors: [errEl] }), null, null);
  st = ctx.inspectVidsImageUploadState();
  assert.strictEqual(st.hasError, true);
  assert.strictEqual(st.ready, false);

  // 2f. Decoded, opaque, no spinner, no error, invisible spinner ignored -> ACCEPTED
  let hiddenSpinner = makeMockEl({ hidden: true, style: { display: "none", visibility: "hidden", opacity: "0" } });
  let removeBtn = makeMockEl({ rect: { width: 24, height: 24 } });
  ctx = buildSandbox(makeScope({ img: imgOk, spinners: [hiddenSpinner], removeBtn }), null, null);
  st = ctx.inspectVidsImageUploadState();
  assert.strictEqual(st.ready, true);
  assert.strictEqual(st.hasRemoveBtn, true);
  assert.strictEqual(ctx.hasVidsUploadedImagePreview(), true);

  // 3a. fillVidsPromptAndSubmit(requireImage: true) MUST throw if image disappears
  const editor = makeMockEl({ textContent: "" });
  const genBtnDisabled = makeMockEl({ disabled: true, attrs: { "aria-disabled": "true" } });
  ctx = buildSandbox(makeScope({ img: null }), editor, genBtnDisabled);
  await assert.rejects(
    () => ctx.fillVidsPromptAndSubmit("test prompt", { requireImage: true }),
    (err) => err && err.code === "VIDS_IMAGE_NOT_READY"
  );
  assert.strictEqual(genBtnDisabled._clicked, undefined, "must not click Generate when image missing");

  // 3b. fillVidsPromptAndSubmit(requireImage: true) MUST NOT force-enable disabled Generate button
  ctx = buildSandbox(makeScope({ img: imgOk, removeBtn }), editor, genBtnDisabled);
  await assert.rejects(
    () => ctx.fillVidsPromptAndSubmit("test prompt", { requireImage: true }),
    (err) => err && err.code === "VIDS_IMAGE_NOT_READY"
  );
  assert.strictEqual(genBtnDisabled.disabled, true, "must never strip disabled when requireImage is true");
  assert.strictEqual(genBtnDisabled._clicked, undefined, "must not click disabled Generate when requireImage is true");

  // 3c. fillVidsPromptAndSubmit(requireImage: true) succeeds when image ready & button enabled
  const genBtnEnabled = makeMockEl({ disabled: false, rect: { left: 10, top: 10, width: 40, height: 40 } });
  ctx = buildSandbox(makeScope({ img: imgOk, removeBtn }), editor, genBtnEnabled);
  await ctx.fillVidsPromptAndSubmit("test prompt", { requireImage: true });
  assert.strictEqual(genBtnEnabled._clicked, true, "should click enabled Generate when image ready");

  console.log("PASS - test_vids_image_upload_guard.js (all upload readiness & pre-submit guard assertions passed)");
})().catch((err) => {
  console.error("FAIL:", err);
  process.exit(1);
});
