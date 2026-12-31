// 单元测试：Google Flow Omni 1.2 Flash 模型匹配、JSON 归一化与 <flow-duration-slider> 逐秒滑块闭环控制
// 运行：node tests/test_flow_omni12_dom.js
"use strict";
const fs = require("fs");
const path = require("path");
const assert = require("assert");

const src = fs.readFileSync(path.join(__dirname, "..", "extension", "injects", "ui.js"), "utf8");

function extractBlock(startMarker, endMarker) {
  const s = src.indexOf(startMarker);
  const e = src.indexOf(endMarker, s);
  assert.ok(s !== -1 && e !== -1 && e > s, `未能定位代码段: ${startMarker} -> ${endMarker}`);
  return src.slice(s, e);
}

const normDurCode = extractBlock("  function normalizeDuration(", "  // 手动解析 JSON 数据对接导入");
const durAndModelCode = extractBlock("  function durationError(", "  async function syncPageVideoSettings(");

function createFakeSliderEnv({
  initialSec = 8,
  initialInputValue = "",
  min = 0,
  max = 7,
  step = 1,
  offset = 3,
  respondToNativeInput = true,
  respondToTrackClick = true,
  respondToKeydown = true,
  respondToNativeClick = true,
  hideValueLabel = false,
  ariaValueTextFormatter = null,
  omitSliderAndGroup = false,
  panelModelName = "Omni 1.2 Flash",
  summaryBtnText = "",
  promptBoxOverride = null,
  settingsBtnsInControls = null,
} = {}) {
  let curIdx = initialSec - offset;
  let curSec = initialSec;
  let nativeClickCount = 0;

  const valueLabel = {
    get textContent() { return `${curSec} 秒`; },
  };
  const syncAriaValueText = () => {
    input._attrs["aria-valuetext"] = typeof ariaValueTextFormatter === "function"
      ? ariaValueTextFormatter(curSec, curIdx)
      : String(curIdx);
  };
  const track = {
    getBoundingClientRect() { return { left: 100, top: 200, width: 210, height: 20 }; },
    dispatchEvent(ev) {
      if (ev.type === "mousedown" && respondToTrackClick && Number.isFinite(ev.clientX)) {
        const ratio = Math.max(0, Math.min(1, (ev.clientX - 100) / 210));
        curIdx = Math.max(min, Math.min(max, Math.round(min + ratio * (max - min))));
        curSec = curIdx + offset;
        input._val = String(curIdx);
        syncAriaValueText();
      }
      return true;
    },
  };
  const input = {
    _val: initialInputValue,
    _attrs: {
      min: String(min),
      max: String(max),
      step: String(step),
      "aria-label": "时长",
      "aria-valuetext": typeof ariaValueTextFormatter === "function"
        ? ariaValueTextFormatter(initialSec, initialSec - offset)
        : String(curIdx),
    },
    get value() { return this._val; },
    set value(v) { this._val = String(v); },
    min: String(min),
    max: String(max),
    step: String(step),
    focus() {},
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; },
    closest(sel) { return sel === "mat-slider" ? sliderEl : null; },
    getBoundingClientRect() { return track.getBoundingClientRect(); },
    dispatchEvent(ev) {
      if (ev.type === "input" && respondToNativeInput) {
        const n = Number(this._val);
        if (Number.isFinite(n)) {
          curIdx = Math.max(min, Math.min(max, Math.round(n)));
          curSec = curIdx + offset;
          syncAriaValueText();
        }
      } else if (ev.type === "keydown" && respondToKeydown) {
        if (ev.key === "ArrowRight") curIdx = Math.min(max, curIdx + step);
        else if (ev.key === "ArrowLeft") curIdx = Math.max(min, curIdx - step);
        curSec = curIdx + offset;
        this._val = String(curIdx);
        syncAriaValueText();
      }
      return true;
    },
  };
  const sliderEl = {
    querySelector(sel) {
      if (sel.includes("mdc-slider__track")) return track;
      return null;
    },
  };
  const leafSecEl = {
    children: [],
    get textContent() { return `${curSec} 秒`; },
  };
  const host = {
    querySelector(sel) {
      if (sel.includes('input[type="range"]')) return input;
      if (sel.includes("duration-slider-value")) return hideValueLabel ? null : valueLabel;
      return null;
    },
    querySelectorAll() {
      return [leafSecEl];
    },
  };
  const panelModelEl = {
    get textContent() { return panelModelName; },
  };
  const overlay = {
    querySelector(sel) {
      if (sel.includes("model-select-trigger-content")) return panelModelEl;
      if (omitSliderAndGroup) return null;
      if (sel.includes("flow-duration-slider")) return host;
      if (sel.includes("duration-slider-value")) return hideValueLabel ? null : valueLabel;
      return null;
    },
    querySelectorAll() { return []; },
  };
  const defaultSummaryBtn = summaryBtnText ? { textContent: summaryBtnText, querySelectorAll() { return []; } } : null;
  const fakeDoc = {
    querySelector(sel) {
      if (sel.includes("flow-prompt-box-settings")) return overlay;
      if (sel === "button.settings-trigger-button") return defaultSummaryBtn;
      if (sel.includes("flow-prompt-box") && !sel.includes("settings")) return promptBoxOverride;
      return null;
    },
    querySelectorAll(sel) {
      if (sel.includes("submit-controls") && Array.isArray(settingsBtnsInControls)) {
        return settingsBtnsInControls;
      }
      return [];
    },
  };
  const fakeWin = { dispatchEvent() {} };
  const fakeConsole = { log() {}, warn() {}, error() {} };
  const mockSendToExtension = async (action, payload) => {
    if (action === "nativeClick" && respondToNativeClick && Number.isFinite(payload?.x)) {
      nativeClickCount++;
      const ratio = Math.max(0, Math.min(1, (payload.x - 100) / 210));
      curIdx = Math.max(min, Math.min(max, Math.round(min + ratio * (max - min))));
      curSec = curIdx + offset;
      input._val = String(curIdx);
      syncAriaValueText();
      return { ok: true };
    }
    return { ok: false };
  };

  const fn = new Function(
    "document", "window", "console", "Event", "InputEvent", "MouseEvent", "KeyboardEvent", "PointerEvent", "HTMLInputElement", "delay", "isStopRequested", "findFlowGenerateButton", "fcIsVisible", "sendToExtension",
    `
    ${normDurCode}
    ${durAndModelCode}
    return { applyDurationSetting, MODEL_DISPLAY_NAMES, isModelNameMatch, findModelTriggerButtonInOverlay, findOpenModelMenuEntries, switchModelInPanel, findFlowDurationSlider, findFlowSettingsTriggerButton, detectInsufficientCreditsWarning };
    `
  );

  class FakeEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } }
  const api = fn(
    fakeDoc,
    fakeWin,
    fakeConsole,
    FakeEvent,
    FakeEvent,
    FakeEvent,
    FakeEvent,
    FakeEvent,
    { prototype: {} },
    () => Promise.resolve(),
    false,
    () => promptBoxOverride?._genBtn || null,
    () => true,
    mockSendToExtension,
  );
  return { api, getSec: () => curSec, getIdx: () => curIdx, getNativeClickCount: () => nativeClickCount, input };
}

(async () => {
  // 1) Verify UI HTML contains Omni 1.2 Flash as default option AND retired Omni 1.1 is removed
  assert.ok(src.includes('<option value="omni_1_2_flash" selected>Omni 1.2 Flash (默认)</option>'), "Missing Omni 1.2 default option");
  assert.ok(!src.includes('<option value="omni_1_1_flash">'), "Retired Omni 1.1 option should not be in UI select");
  assert.ok(src.includes('videoModel: "omni_1_2_flash"'), "Default videoModel must be omni_1_2_flash");

  // 2) Model matching strictly distinguishes Omni 1.2 Flash and maps retired omni_1_1_flash -> Omni 1.2 Flash
  {
    const { api } = createFakeSliderEnv();
    assert.strictEqual(api.MODEL_DISPLAY_NAMES.omni_1_2_flash, "Omni 1.2 Flash");
    assert.strictEqual(api.MODEL_DISPLAY_NAMES.omni_1_1_flash, "Omni 1.2 Flash");
    assert.strictEqual(api.isModelNameMatch("Omni 1.2 Flash", "Omni 1.2 Flash", "omni_1_2_flash"), true);
    assert.strictEqual(api.isModelNameMatch("Omni 1.2 Flash [测试版]", "Omni 1.2 Flash", "omni_1_2_flash"), true);
    assert.strictEqual(api.isModelNameMatch("Omni 1.1 Flash", "Omni 1.2 Flash", "omni_1_2_flash"), false);
    assert.strictEqual(api.isModelNameMatch("Omni 1.2 Flash", "Omni 1.1 Flash", "omni_1_1_flash"), false);
    console.log("ok - MODEL_DISPLAY_NAMES and isModelNameMatch map retired omni_1_1_flash to Omni 1.2 Flash cleanly");
  }

  // 3) <flow-duration-slider> Strategy 1 (direct native value + input/change) across ALL 3..10s
  for (const target of [3, 4, 5, 6, 7, 8, 9, 10]) {
    const env = createFakeSliderEnv({ initialSec: 8, respondToNativeInput: true, respondToTrackClick: false, respondToKeydown: false });
    await env.api.applyDurationSetting(target);
    assert.strictEqual(env.getSec(), target, `Strategy 1 failed for ${target}s`);
    assert.strictEqual(env.getIdx(), target - 3, `Index mismatch for ${target}s`);
  }
  console.log("ok - <flow-duration-slider> Strategy 1 sets every integer second 3..10s accurately");

  // 4) Strategy 2 (track pointer click fallback when native setter is ignored by framework)
  for (const target of [3, 6, 7, 10]) {
    const env = createFakeSliderEnv({ initialSec: 8, respondToNativeInput: false, respondToTrackClick: true, respondToKeydown: false });
    await env.api.applyDurationSetting(target);
    assert.strictEqual(env.getSec(), target, `Strategy 2 track click failed for ${target}s`);
  }
  console.log("ok - <flow-duration-slider> Strategy 2 track click fallback works accurately");

  // 5) Strategy 3 (closed-loop ArrowLeft/ArrowRight stepping when both setter & track click are ignored)
  for (const target of [3, 5, 7, 9, 10]) {
    const env = createFakeSliderEnv({ initialSec: 8, respondToNativeInput: false, respondToTrackClick: false, respondToKeydown: true });
    await env.api.applyDurationSetting(target);
    assert.strictEqual(env.getSec(), target, `Strategy 3 keyboard stepping failed for ${target}s`);
  }
  console.log("ok - <flow-duration-slider> Strategy 3 closed-loop keyboard calibration works accurately");

  // 6) Clamping out-of-range durations (2s -> 3s, 14s -> 10s when max=7)
  {
    const envLo = createFakeSliderEnv({ initialSec: 8 });
    await envLo.api.applyDurationSetting(2);
    assert.strictEqual(envLo.getSec(), 3);
    const envHi = createFakeSliderEnv({ initialSec: 8 });
    await envHi.api.applyDurationSetting(14);
    assert.strictEqual(envHi.getSec(), 10);
    console.log("ok - <flow-duration-slider> clamps out-of-range targets to real slider bounds [3..10s]");
  }

  // 7) JSON import normalization block normalizes omni_1_2_flash AND retired omni_1_1_flash -> omni_1_2_flash
  {
    const modelNormBlock = extractBlock("      const rawModel = String(item.model", "      const rawInterval = item.interval");
    const parseModel = new Function("item", "state", `${modelNormBlock}\nreturn taskModel;`);
    const st = { settings: { videoModel: "omni_1_2_flash" } };
    assert.strictEqual(parseModel({ model: "omni_1_2_flash" }, st), "omni_1_2_flash");
    assert.strictEqual(parseModel({ model: "Omni 1.2 Flash" }, st), "omni_1_2_flash");
    assert.strictEqual(parseModel({ model: "omni_1_1_flash" }, st), "omni_1_2_flash");
    assert.strictEqual(parseModel({ model: "Omni 1.1 Flash" }, st), "omni_1_2_flash");
    assert.strictEqual(parseModel({ model: "veo_3_1_fast" }, st), "veo_3_1_fast");
    assert.strictEqual(parseModel({}, st), "omni_1_2_flash");
    console.log("ok - JSON import normalization maps omni_1_2_flash and retired omni_1_1_flash cleanly");
  }

  // 8) Verify VIDEO_FRAMES single start-frame mode (oral ending)
  {
    assert.ok(src.includes('const isExplicitFrameMode = String(item.mode || item.footageType || "").trim().toUpperCase() === "VIDEO_FRAMES";'));
    assert.ok(src.includes('const rawRefs = isExplicitFrameMode\n        ? []'));
    assert.ok(src.includes('const useMultiRefFlow = !hasEndImageToAttach && targetFootage === "VIDEO_REFERENCES" && refImgList.length > 0;'));
    assert.ok(src.includes('await attachImageToPage(image, targetFootage, "start");'));
    assert.ok(src.includes('if (hasEndImageToAttach) {\n      await cleanupPageOverlays();\n      try {\n        await attachImageToPage(endImage, targetFootage, "end");'));
    assert.ok(!src.includes('@image1'), "Flow ui.js must NEVER auto-prepend/append @image1 to prompts");

    const item = {
      platform: "flow",
      mode: "VIDEO_FRAMES",
      model: "omni_1_2_flash",
      aspect_ratio: "9:16",
      duration: 10,
      image_name: "K1_oral.png",
      local_image_path: "D:\\story\\01_Test\\SEG_Oral\\K1_oral.png",
      end_image_name: "",
      end_local_image_path: "",
      images: [{ name: "K1_oral.png", path: "D:\\story\\01_Test\\SEG_Oral\\K1_oral.png" }, { name: "extra.png", path: "D:\\story\\extra.png" }],
      reference_images: [],
      prompt: "镜头固定中景，人物面带微笑面向镜头用自然语速口播结尾台词。"
    };
    const isExplicitFrameMode = String(item.mode || item.footageType || "").trim().toUpperCase() === "VIDEO_FRAMES";
    const rawRefs = isExplicitFrameMode ? [] : (Array.isArray(item.reference_images) ? item.reference_images : item.images);
    const hasEndImage = Boolean(item.end_image_name || item.end_local_image_path);
    const targetFootage = hasEndImage ? "VIDEO_FRAMES" : (item.mode || "VIDEO_FRAMES");
    const useMultiRefFlow = !hasEndImage && targetFootage === "VIDEO_REFERENCES" && rawRefs.length > 0;
    assert.strictEqual(isExplicitFrameMode, true);
    assert.strictEqual(rawRefs.length, 0, "VIDEO_FRAMES must NOT populate multi-ref array");
    assert.strictEqual(hasEndImage, false, "Single start-frame mode must have NO end image");
    assert.strictEqual(targetFootage, "VIDEO_FRAMES");
    assert.strictEqual(useMultiRefFlow, false);
    console.log("ok - VIDEO_FRAMES single start-frame mode isolates start slot only, requires no end frame, and keeps prompt verbatim");
  }

  // 9) Omni 1.2 expanded 3..15s range (min=0, max=12, offset=3) & 20-credit account lowering 10s->6s / 15s->6s across all 3 strategies
  for (const [label, opts] of [
    ["Strategy 1", { respondToNativeInput: true, respondToTrackClick: false, respondToKeydown: false }],
    ["Strategy 2", { respondToNativeInput: false, respondToTrackClick: true, respondToKeydown: false }],
    ["Strategy 3", { respondToNativeInput: false, respondToTrackClick: false, respondToKeydown: true }],
  ]) {
    for (const [initSec, target] of [[10, 6], [15, 6], [10, 3], [6, 13], [6, 15]]) {
      const env = createFakeSliderEnv({ initialSec: initSec, min: 0, max: 12, offset: 3, ...opts });
      await env.api.applyDurationSetting(target, "omni_1_2_flash");
      assert.strictEqual(env.getSec(), target, `${label} failed ${initSec}s -> ${target}s`);
    }
  }
  console.log("ok - Omni 1.2 3..15s range (incl. 10s->6s / 15s->6s / 6s->15s) works across Strategies 1, 2, and 3");

  // 10) aria-valuetext="10 秒" / "10s" MUST NOT be confused with slider index 10 when input.value="7"
  for (const fmt of [(sec) => `${sec} 秒`, (sec) => `${sec}s`]) {
    const env = createFakeSliderEnv({
      initialSec: 10,
      min: 0,
      max: 12,
      offset: 3,
      ariaValueTextFormatter: fmt,
      respondToNativeInput: false,
      respondToTrackClick: false,
      respondToKeydown: true,
    });
    env.input.value = "7";
    await env.api.applyDurationSetting(6, "omni_1_2_flash");
    assert.strictEqual(env.getSec(), 6, "Must lower 10s -> 6s without confusing unit valuetext with index");
    assert.strictEqual(env.getIdx(), 3, "Slider index for 6s with offset=3 must be 3, NOT 6!");
  }
  console.log("ok - aria-valuetext with units ('10 秒' / '10s') is not confused with raw index");

  // 11) Direct-seconds slider (min=3, max=15, offset=0) AND missing .duration-slider-value fallback
  {
    const envDirect = createFakeSliderEnv({ initialSec: 10, min: 3, max: 15, offset: 0 });
    await envDirect.api.applyDurationSetting(6, "omni_1_2_flash");
    assert.strictEqual(envDirect.getSec(), 6);
    assert.strictEqual(envDirect.getIdx(), 6);

    const envNoLabel = createFakeSliderEnv({
      initialSec: 10,
      min: 0,
      max: 12,
      offset: 3,
      hideValueLabel: true,
      ariaValueTextFormatter: (sec) => `${sec} 秒`,
    });
    await envNoLabel.api.applyDurationSetting(6, "omni_1_2_flash");
    assert.strictEqual(envNoLabel.getSec(), 6);
    console.log("ok - direct-seconds slider [3..15] and missing .duration-slider-value fallback work accurately");
  }

  // 12) Exclamation-mark / insufficient-credits resilience
  {
    const exclBtn = {
      textContent: "error_outline",
      className: "credit-warning-btn",
      getAttribute() { return "积分不足，需要更多点数"; },
      querySelectorAll() { return [{ textContent: "error_outline" }]; },
    };
    const realSettingsBtn = {
      textContent: "tune 视频 帧 9:16 720p x1",
      className: "mat-mdc-button",
      getAttribute(k) { return k === "aria-label" ? "设置" : ""; },
      querySelectorAll() { return [{ textContent: "tune" }]; },
    };
    const warnBox = {
      _genBtn: null,
      textContent: "需要升级或积分不足",
      querySelector() { return null; },
      querySelectorAll() { return [exclBtn]; },
    };
    const envWarn = createFakeSliderEnv({
      promptBoxOverride: warnBox,
      settingsBtnsInControls: [exclBtn, realSettingsBtn],
    });
    assert.strictEqual(envWarn.api.findFlowSettingsTriggerButton(), realSettingsBtn, "Must skip exclamation button and pick real settings button");
    assert.strictEqual(envWarn.api.detectInsufficientCreditsWarning(), true, "Must detect insufficient-credits state when gen button hidden and warning present");

    const okBox = {
      _genBtn: { disabled: false, hasAttribute() { return false; }, getAttribute() { return null; }, classList: { contains() { return false; } } },
      textContent: "正常提示词",
      querySelector() { return null; },
      querySelectorAll() { return []; },
    };
    const envOk = createFakeSliderEnv({ promptBoxOverride: okBox });
    assert.strictEqual(envOk.api.detectInsufficientCreditsWarning(), false, "Must return false when gen button is active and no credit warning");

    const envOmniMissing = createFakeSliderEnv({ omitSliderAndGroup: true, panelModelName: "Omni 1.2 Flash" });
    await assert.rejects(() => envOmniMissing.api.applyDurationSetting(6, "omni_1_2_flash"), err => err && err.configurationError === true);

    const envVeoMissing = createFakeSliderEnv({ omitSliderAndGroup: true, panelModelName: "Veo 3.1 - Fast" });
    await envVeoMissing.api.applyDurationSetting(6, "veo_3_1_fast");
    console.log("ok - Exclamation-mark resilience and strict Omni duration guard verified");
  }

  // 13) Exact live HTML5 midpoint bug: <input type="range" min="0" max="12" aria-valuetext="3"> with browser default input.value="6"
  {
    const envMid = createFakeSliderEnv({
      initialSec: 6,
      initialInputValue: "6",
      min: 0,
      max: 12,
      offset: 3,
    });
    await envMid.api.applyDurationSetting(8, "omni_1_2_flash");
    assert.strictEqual(envMid.getSec(), 8, "Must set 8s using offset=3 (not midpoint offset=0)");
    assert.strictEqual(envMid.getIdx(), 5, "8s on 3..15s slider must map to index 5 (not 8)");

    const envFrom10 = createFakeSliderEnv({
      initialSec: 10,
      initialInputValue: "6",
      min: 0,
      max: 12,
      offset: 3,
      respondToNativeInput: false,
      respondToTrackClick: false,
      respondToKeydown: true,
    });
    await envFrom10.api.applyDurationSetting(6, "omni_1_2_flash");
    assert.strictEqual(envFrom10.getSec(), 6);
    assert.strictEqual(envFrom10.getIdx(), 3);
    console.log("ok - HTML5 range midpoint default ('6') does not corrupt offset calculation");
  }

  // 14) Strategy 4 CDP hardware nativeClick fallback when DOM setters/events/keys are all ignored
  {
    const envCdp = createFakeSliderEnv({
      initialSec: 10,
      initialInputValue: "6",
      min: 0,
      max: 12,
      offset: 3,
      respondToNativeInput: false,
      respondToTrackClick: false,
      respondToKeydown: false,
      respondToNativeClick: true,
    });
    await envCdp.api.applyDurationSetting(6, "omni_1_2_flash");
    assert.strictEqual(envCdp.getSec(), 6, "Strategy 4 nativeClick must adjust 10s -> 6s");
    assert.strictEqual(envCdp.getIdx(), 3);
    assert.strictEqual(envCdp.getNativeClickCount(), 1);
    console.log("ok - Strategy 4 CDP nativeClick fallback works accurately");
  }

  // 15) findFlowSettingsTriggerButton skips both exclamation button AND mute toggle button in submit-controls
  {
    const exclBtn = {
      textContent: "error_outline",
      className: "credit-warning-btn",
      getAttribute() { return "积分不足"; },
      querySelectorAll() { return [{ textContent: "error_outline" }]; },
    };
    const muteBtn = {
      textContent: "volume_off",
      className: "mat-mdc-icon-button",
      getAttribute(k) { return k === "aria-label" ? "静音" : ""; },
      querySelectorAll() { return [{ textContent: "volume_off" }]; },
    };
    const summaryPillBtn = {
      textContent: "视频 · 720p · 6 秒 crop_9_16 x1",
      className: "mat-mdc-button",
      getAttribute() { return ""; },
      querySelectorAll() { return [{ textContent: "crop_9_16" }]; },
    };
    const envBtns = createFakeSliderEnv({
      settingsBtnsInControls: [exclBtn, muteBtn, summaryPillBtn],
    });
    assert.strictEqual(envBtns.api.findFlowSettingsTriggerButton(), summaryPillBtn, "Must skip mute & warning buttons and pick settings summary pill");
    console.log("ok - findFlowSettingsTriggerButton ignores mute toggle and prefers summary pill");
  }

  // 16) Active 3 Google Flow models: Omni 1.2 Flash, Veo 3.1 - Lite, Veo 3.1 - Lite [Lower Priority] (Ultra free)
  {
    assert.ok(
      src.includes('<option value="veo_3_1_lite">Veo 3.1 - Lite</option>'),
      "Missing veo_3_1_lite option in cfg-model select"
    );
    assert.ok(
      src.includes('<option value="veo_3_1_lite_low_priority">Veo 3.1 - Lite [Lower Priority] (Ultra免费)</option>'),
      "Missing veo_3_1_lite_low_priority option in cfg-model select"
    );
    const { api } = createFakeSliderEnv();
    const lowKey = "veo_3_1_lite_low_priority";
    const slugAlias = "veo-3.1-lite-no-watermark-public";
    assert.strictEqual(api.MODEL_DISPLAY_NAMES[lowKey], "Veo 3.1 - Lite [Lower Priority]");
    assert.strictEqual(api.MODEL_DISPLAY_NAMES[slugAlias], "Veo 3.1 - Lite [Lower Priority]");

    // Strict 3-way separation across the exact Flow dropdown labels
    assert.strictEqual(api.isModelNameMatch("Veo 3.1 - Lite [Lower Priority]", "Veo 3.1 - Lite [Lower Priority]", lowKey), true);
    assert.strictEqual(api.isModelNameMatch("Veo 3.1 - Lite [Lower Priority]", "Veo 3.1 - Lite [Lower Priority]", slugAlias), true);
    assert.strictEqual(api.isModelNameMatch("Veo 3.1 - Lite", "Veo 3.1 - Lite", "veo_3_1_lite"), true);
    assert.strictEqual(api.isModelNameMatch("Veo 3.1 - Lite", "Veo 3.1 - Lite [Lower Priority]", lowKey), false);
    assert.strictEqual(api.isModelNameMatch("Veo 3.1 - Lite [Lower Priority]", "Veo 3.1 - Lite", "veo_3_1_lite"), false);
    assert.strictEqual(api.isModelNameMatch("Omni 1.2 Flash", "Veo 3.1 - Lite", "veo_3_1_lite"), false);
    assert.strictEqual(api.isModelNameMatch("Omni 1.2 Flash", "Veo 3.1 - Lite [Lower Priority]", lowKey), false);

    const modelNormBlock = extractBlock("      const rawModel = String(item.model", "      const rawInterval = item.interval");
    const parseModel = new Function("item", "state", `${modelNormBlock}\nreturn taskModel;`);
    const st = { settings: { videoModel: "omni_1_2_flash" } };
    assert.strictEqual(parseModel({ model: "veo_3_1_lite_low_priority" }, st), lowKey);
    assert.strictEqual(parseModel({ model: "Veo 3.1 - Lite [Lower Priority]" }, st), lowKey);
    assert.strictEqual(parseModel({ model: "veo-3.1-lite-no-watermark-public" }, st), lowKey);
    assert.strictEqual(parseModel({ model: "veo_3_1_lite_no_watermark_public" }, st), lowKey);
    assert.strictEqual(parseModel({ model: "Veo 3.1 Lite No Watermark" }, st), lowKey);
    assert.strictEqual(parseModel({ model: "veo_3_1_lite" }, st), "veo_3_1_lite");
    assert.strictEqual(parseModel({ model: "Veo 3.1 - Lite" }, st), "veo_3_1_lite");
    console.log("ok - 3 active Flow models (Omni 1.2 / Veo 3.1 Lite / Veo 3.1 Lite [Lower Priority]) parse & separate strictly");
  }

  // 17) Full switchModelInPanel DOM test against exact Angular Material <div class="mat-mdc-menu-content"><flow-menu-item> structure
  for (const scenario of [
    { name: "DOM click Omni -> Veo 3.1 - Lite", start: "Omni 1.2 Flash", target: "veo_3_1_lite", expectText: "Veo 3.1 - Lite", domClickWorks: true },
    { name: "DOM click Omni -> Veo 3.1 - Lite [Lower Priority]", start: "Omni 1.2 Flash", target: "veo_3_1_lite_low_priority", expectText: "Veo 3.1 - Lite [Lower Priority]", domClickWorks: true },
    { name: "Alias veo-3.1-lite-no-watermark-public -> Veo 3.1 - Lite [Lower Priority]", start: "Veo 3.1 - Lite", target: "veo-3.1-lite-no-watermark-public", expectText: "Veo 3.1 - Lite [Lower Priority]", domClickWorks: true },
    { name: "CDP nativeClick fallback when Angular ignores synthetic click", start: "Omni 1.2 Flash", target: "veo_3_1_lite_low_priority", expectText: "Veo 3.1 - Lite [Lower Priority]", domClickWorks: false },
  ]) {
    let curModel = scenario.start;
    let menuOpen = false;
    let cdpClicks = 0;

    const decoyTriggerBtn = {
      textContent: "其他设置 arrow_drop_down",
      getAttribute() { return ""; },
      querySelector() { return null; },
      click() { throw new Error("Must NOT click unrelated mat-mdc-menu-trigger!"); },
    };
    const triggerContentSpan = { get textContent() { return curModel; }, closest(sel) { return sel === "button" ? modelTriggerBtn : null; } };
    const modelTriggerBtn = {
      get textContent() { return `${curModel} arrow_drop_down`; },
      getAttribute(k) { return k === "aria-label" ? "选择模型系列" : ""; },
      querySelector(sel) { return sel.includes("model-select-trigger-content") ? triggerContentSpan : null; },
      getBoundingClientRect() { return { left: 200, top: 300, width: 140, height: 32 }; },
      click() { if (scenario.domClickWorks) menuOpen = true; },
    };
    const makeMenuBtn = (label, idx) => {
      const labelSpan = { textContent: label };
      const btn = {
        textContent: label,
        getAttribute(k) { return k === "role" ? "menuitem" : ""; },
        querySelector(sel) { return sel.includes("label") ? labelSpan : null; },
        closest(sel) { return sel.includes("selected") && curModel === label ? {} : null; },
        getBoundingClientRect() { return { left: 200, top: 350 + idx * 40, width: 220, height: 36 }; },
        click() {
          if (scenario.domClickWorks) {
            curModel = label;
            menuOpen = false;
          }
        },
      };
      return btn;
    };
    const menuBtns = [
      makeMenuBtn("Omni 1.2 Flash", 0),
      makeMenuBtn("Veo 3.1 - Lite", 1),
      makeMenuBtn("Veo 3.1 - Lite [Lower Priority]", 2),
    ];
    const menuContentBox = {
      querySelectorAll() { return menuOpen ? menuBtns : []; },
    };
    const overlay = {
      querySelector(sel) {
        if (sel.includes("model-select-trigger-content")) return triggerContentSpan;
        if (sel.includes("选择模型系列")) return modelTriggerBtn;
        if (sel.includes("mat-mdc-menu-trigger")) return decoyTriggerBtn;
        return null;
      },
      querySelectorAll(sel) {
        if (sel === "button") return [decoyTriggerBtn, modelTriggerBtn];
        return [];
      },
    };
    const fakeDoc = {
      querySelector(sel) {
        if (sel.includes("flow-prompt-box-settings")) return overlay;
        if (sel.includes("model-select-trigger-content")) return triggerContentSpan;
        return null;
      },
      querySelectorAll(sel) {
        if (sel.includes("mat-mdc-menu-content")) return menuOpen ? [menuContentBox] : [];
        return [];
      },
      dispatchEvent() {},
    };
    const fakeSend = async (action, payload) => {
      if (action === "nativeClick") {
        cdpClicks++;
        if (!menuOpen && payload.y < 340) {
          menuOpen = true;
        } else if (menuOpen) {
          const hitBtn = menuBtns.find(b => {
            const r = b.getBoundingClientRect();
            return payload.y >= r.top && payload.y <= r.top + r.height;
          });
          if (hitBtn) {
            curModel = hitBtn.textContent;
            menuOpen = false;
          }
        }
        return { ok: true };
      }
      return { ok: false };
    };
    class FakeEv { constructor(t, i = {}) { this.type = t; Object.assign(this, i); } }
    const runner = new Function(
      "document", "window", "console", "Event", "InputEvent", "MouseEvent", "KeyboardEvent", "PointerEvent", "HTMLInputElement", "delay", "isStopRequested", "findFlowGenerateButton", "fcIsVisible", "sendToExtension",
      `${normDurCode}\n${durAndModelCode}\nreturn { switchModelInPanel };`
    )(fakeDoc, { dispatchEvent() {} }, { log() {}, warn() {}, error() {} }, FakeEv, FakeEv, FakeEv, FakeEv, FakeEv, { prototype: {} }, () => Promise.resolve(), false, () => null, () => true, fakeSend);

    const switched = await runner.switchModelInPanel(overlay, scenario.target);
    assert.strictEqual(switched, true, `${scenario.name}: expected switched=true`);
    assert.strictEqual(curModel, scenario.expectText, `${scenario.name}: expected model "${scenario.expectText}", got "${curModel}"`);
    if (!scenario.domClickWorks) {
      assert.ok(cdpClicks >= 2, `${scenario.name}: expected CDP nativeClick fallback for both trigger & menu item`);
    }
    console.log(`ok - switchModelInPanel: ${scenario.name}`);
  }

  console.log("\nAll 17 Flow Omni 1.2 + Model Switch DOM test groups passed.");
})().catch(err => {
  console.error(err);
  process.exit(1);
});
