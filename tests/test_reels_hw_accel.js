// Automated tests for FlowCue Batch Reels Hardware Acceleration (Intel QSV / MF / Multi-Core CPU)
"use strict";

const assert = require("assert");
const EventEmitter = require("events");
const fs = require("fs");
const os = require("os");
const path = require("path");
const vm = require("vm");
const { spawnSync } = require("child_process");

const ROOT = path.join(__dirname, "..");
const optimizer = require(path.join(ROOT, "services", "reels_ffmpeg_optimizer.js"));
const bootstrapSrc = fs.readFileSync(path.join(ROOT, "services", "reels_electron_bootstrap.js"), "utf8");
const patchSrc = fs.readFileSync(path.join(ROOT, "services", "reels_flowcue_enhancements.js"), "utf8");

async function runTests() {
  // 1. Command detection
  assert.strictEqual(optimizer.isFfmpegCommand("ffmpeg"), true);
  assert.strictEqual(optimizer.isFfmpegCommand("C:\\Users\\test\\ffmpeg\\bin\\ffmpeg.exe"), true);
  assert.strictEqual(optimizer.isFfmpegCommand("ffprobe.exe"), false);
  assert.strictEqual(optimizer.isFfmpegCommand("python.exe"), false);

  // 2. Thread budgeting on 20-thread i9 & 8-thread CPU
  const b20_1 = optimizer.computeThreadBudget(1, 20);
  const b20_2 = optimizer.computeThreadBudget(2, 20);
  const b20_4 = optimizer.computeThreadBudget(4, 20);
  assert.strictEqual(b20_1.cpuThreads, 6);
  assert.strictEqual(b20_1.filterThreads, 4);
  assert.ok(b20_4.cpuThreads < b20_1.cpuThreads, "4 concurrent jobs should budget fewer threads per job");
  assert.ok(b20_4.filterThreads <= b20_2.filterThreads);
  const b8_2 = optimizer.computeThreadBudget(2, 8);
  assert.strictEqual(b8_2.cpuThreads, 3);
  assert.strictEqual(b8_2.filterThreads, 2);

  // 3. QSV alpha-overlay rawvideo arg optimization (must preserve input -pix_fmt rgba!)
  const qsvRawArgs = [
    "-y",
    "-reinit_filter", "0", "-stream_loop", "-1", "-i", "C:\\tmp\\bg.mp4",
    "-reinit_filter", "0", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "1080x1920", "-framerate", "30", "-i", "pipe:0",
    "-an",
    "-filter_complex",
    "[0:v]scale=trunc(iw*sar/2)*2:ih:flags=lanczos,setsar=1,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920:0:0,setsar=1,setpts=PTS-STARTPTS,fps=30,format=yuv420p[bg];[1:v]format=yuva420p[fg];[bg][fg]overlay=0:0[outv]",
    "-map", "[outv]",
    "-c:v", "h264_qsv", "-preset", "medium", "-b:v", "2M", "-maxrate", "3M", "-bufsize", "4M",
    "-pix_fmt", "yuv420p", "-frames:v", "90", "C:\\tmp\\out.mp4",
  ];
  const optQsv = optimizer.optimizeFfmpegArgs(qsvRawArgs, { platform: "win32", activeCount: 1, cpuCount: 20 });
  assert.ok(optQsv.includes("-filter_threads"), "Should inject -filter_threads");
  assert.strictEqual(optQsv[optQsv.indexOf("-pix_fmt") + 1], "rgba", "Input -pix_fmt rgba MUST NOT be altered");
  const lastPixIdx = optQsv.lastIndexOf("-pix_fmt");
  assert.strictEqual(optQsv[lastPixIdx + 1], "nv12", "Output QSV -pix_fmt should become nv12");
  assert.strictEqual(optQsv[optQsv.indexOf("-preset") + 1], "faster", "QSV medium preset should upgrade to faster");
  assert.strictEqual(optQsv[optQsv.indexOf("-look_ahead") + 1], "0");
  assert.strictEqual(optQsv[optQsv.indexOf("-async_depth") + 1], "4");
  const fcStr = optQsv[optQsv.indexOf("-filter_complex") + 1];
  assert.ok(!fcStr.includes("flags=lanczos"), "lanczos should be upgraded to bilinear");
  assert.ok(fcStr.includes("flags=bilinear"), "bilinear should be present");
  assert.ok(fcStr.includes("force_original_aspect_ratio=increase:flags=bilinear"));

  // 4. libx264 Windows fallback optimization (removes -threads 1 bottleneck safely via sliced-threads=1)
  const cpuArgs = [
    "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "1080x1920", "-i", "pipe:0",
    "-vf", "scale=in_range=full:out_range=limited",
    "-c:v", "libx264", "-threads", "1", "-preset", "faster", "-b:v", "2M",
    "-pix_fmt", "yuv420p", "C:\\tmp\\cpu.mp4",
  ];
  const optCpu = optimizer.optimizeFfmpegArgs(cpuArgs, { platform: "win32", activeCount: 2, cpuCount: 20 });
  assert.strictEqual(optCpu[optCpu.indexOf("-threads") + 1], "6");
  assert.strictEqual(optCpu[optCpu.indexOf("-x264-params") + 1], "sliced-threads=1");
  assert.strictEqual(optCpu[optCpu.lastIndexOf("-pix_fmt") + 1], "yuv420p", "libx264 keeps yuv420p");

  // 5. libx264 -> h264_mf upgrade path when Windows MF fallback is requested
  const optMf = optimizer.optimizeFfmpegArgs(cpuArgs, {
    platform: "win32", activeCount: 1, cpuCount: 8, upgradeLibx264ToMf: true,
  });
  assert.strictEqual(optMf[optMf.indexOf("-c:v") + 1], "h264_mf");
  assert.strictEqual(optMf[optMf.indexOf("-rate_control") + 1], "cbr");
  assert.strictEqual(optMf[optMf.lastIndexOf("-pix_fmt") + 1], "nv12");
  assert.ok(!optMf.includes("-preset") && !optMf.includes("-x264-params"));

  // 6. mjpeg prepare-bg extraction optimization
  const mjpegArgs = [
    "-y", "-reinit_filter", "0", "-i", "bg.mp4", "-t", "5",
    "-vf", "scale=1080:1920:flags=lanczos", "-r", "30", "-an",
    "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-threads", "1", "-q:v", "2", "frames/frame_%06d.jpg",
  ];
  const optMjpeg = optimizer.optimizeFfmpegArgs(mjpegArgs, { platform: "win32", activeCount: 1, cpuCount: 20 });
  assert.strictEqual(optMjpeg[optMjpeg.indexOf("-threads") + 1], "4");
  assert.ok(optMjpeg[optMjpeg.indexOf("-vf") + 1].includes("flags=bilinear"));

  // 7. Probes & audio-mix (-c:v copy) MUST remain untouched
  const probeArgs = ["-y", "-f", "rawvideo", "-i", "pipe:0", "-c:v", "h264_qsv", "-pix_fmt", "yuv420p", "C:\\tmp\\gpu_probe_1.mp4"];
  assert.strictEqual(optimizer.optimizeFfmpegArgs(probeArgs, { platform: "win32" }), probeArgs);
  const copyMixArgs = ["-y", "-i", "temp.mp4", "-i", "voice.wav", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "final.mp4"];
  assert.strictEqual(optimizer.optimizeFfmpegArgs(copyMixArgs, { platform: "win32" }), copyMixArgs);

  // 8. Mock child_process install & active process lifecycle tracking
  optimizer._resetStateForTest();
  const capturedCalls = [];
  const fakeChild = new EventEmitter();
  const fakeCp = {
    spawn(cmd, args, opts) {
      capturedCalls.push({ type: "spawn", cmd, args, opts });
      return fakeChild;
    },
    execFile(file, args, opts, cb) {
      capturedCalls.push({ type: "execFile", file, args });
      return new EventEmitter();
    },
  };
  assert.strictEqual(optimizer.installFfmpegOptimizer(fakeCp), true);
  assert.strictEqual(optimizer.installFfmpegOptimizer(fakeCp), false, "Should be idempotent");
  fakeCp.spawn("C:\\bin\\ffmpeg.exe", qsvRawArgs, {});
  assert.strictEqual(optimizer._getActiveEncodeCount(), 1);
  assert.strictEqual(capturedCalls[0].args[capturedCalls[0].args.lastIndexOf("-pix_fmt") + 1], "nv12");
  fakeChild.emit("close", 0);
  assert.strictEqual(optimizer._getActiveEncodeCount(), 0);

  // 9. patchWysiwygRawvideoService: QSV enrichment & Windows MF fallback
  const mockRawQsv = {
    async handleWysiwygIPC(action) {
      if (action === "probe-gpu") return { available: true, name: "Intel QSV" };
      return "session-1";
    },
  };
  assert.strictEqual(optimizer.patchWysiwygRawvideoService(mockRawQsv), true);
  const qsvProbe = await mockRawQsv.handleWysiwygIPC("probe-gpu", {});
  assert.strictEqual(qsvProbe.available, true);
  assert.strictEqual(qsvProbe.codec, "h264_qsv");
  assert.ok(qsvProbe.name.includes("Intel QSV"));

  if (process.platform === "win32") {
    const mockRawMf = {
      async handleWysiwygIPC(action) {
        if (action === "probe-gpu") return { available: false, name: "CPU" };
        return "session-mf";
      },
    };
    optimizer.patchWysiwygRawvideoService(mockRawMf, { probeMf: () => true });
    const mfProbe = await mockRawMf.handleWysiwygIPC("probe-gpu", {});
    assert.strictEqual(mfProbe.available, true);
    assert.strictEqual(mfProbe.codec, "h264_mf");
  }

  // 10. Static verification of reels_electron_bootstrap.js wiring
  assert.ok(bootstrapSrc.includes("disable-renderer-backgrounding"), "Bootstrap must disable renderer backgrounding");
  assert.ok(bootstrapSrc.includes("setBackgroundThrottling(false)"), "Bootstrap must disable webContents throttling");
  const optPos = bootstrapSrc.indexOf("reels_ffmpeg_optimizer.js");
  const mainReqPos = bootstrapSrc.indexOf("require(path.join(VIDEOKIT_ROOT, 'electron', 'main.js'))");
  assert.ok(optPos > 0 && mainReqPos > optPos, "FFmpeg optimizer MUST be installed before requiring VideoKit main.js");

  // 11. Renderer enhancements VM test: hardware default auto-apply, confirm-dialog suppression, & user override respect
  const store = new Map();
  const byId = new Map();
  function makeEl(tag, id, value = "", checked = false) {
    const children = [];
    const el = {
      tagName: tag.toUpperCase(),
      id,
      value,
      checked,
      textContent: "",
      title: "",
      style: {},
      children,
      parentElement: null,
      _listeners: {},
      appendChild(c) { children.push(c); c.parentElement = this; return c; },
      insertAdjacentElement(pos, node) {
        if (pos === "afterend" && this.parentElement) {
          const idx = this.parentElement.children.indexOf(this);
          this.parentElement.children.splice(idx + 1, 0, node);
          node.parentElement = this.parentElement;
          if (node.id) byId.set(node.id, node);
        }
        return node;
      },
      addEventListener(t, fn) { (this._listeners[t] = this._listeners[t] || []).push(fn); },
      click() { (this._listeners.click || []).forEach(fn => fn({ preventDefault() {}, stopPropagation() {} })); },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      closest() { return null; },
    };
    if (id) byId.set(id, el);
    return el;
  }

  const row = makeEl("div", "export-row");
  const engineEl = makeEl("select", "reels-export-engine", "precise");
  const descEl = makeEl("span", "reels-export-engine-desc");
  const concEl = makeEl("input", "reels-export-concurrency", "1");
  const concRangeEl = makeEl("input", "reels-export-concurrency-range", "1");
  const gpuCb = makeEl("input", "reels-use-gpu", "", false);
  [engineEl, descEl, concEl, concRangeEl, gpuCb].forEach(c => row.appendChild(c));

  let updateUiCalled = 0;
  let saveSettingsCalled = 0;
  const toasts = [];
  const exportDefaults = { "reels-export-engine": "precise", "reels-export-concurrency": "1" };

  const sandbox = {
    console,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    navigator: { hardwareConcurrency: 20 },
    REELS_EXPORT_SETTING_DEFAULTS: exportDefaults,
    reelsUpdateExportEngineUI: () => { updateUiCalled += 1; },
    _saveReelsExportSettings: () => { saveSettingsCalled += 1; },
    showToast: (msg) => { toasts.push(msg); },
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => { store.set(k, String(v)); },
      removeItem: (k) => { store.delete(k); },
    },
    MutationObserver: class { observe() {} disconnect() {} },
    Storage: { prototype: { setItem() {}, removeItem() {} } },
    Event: class { constructor(t) { this.type = t; } },
    document: {
      readyState: "complete",
      head: makeEl("head", "head"),
      body: row,
      documentElement: row,
      getElementById: (id) => byId.get(id) || null,
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: (tag) => makeEl(tag, ""),
      addEventListener: () => {},
    },
    window: null,
  };
  sandbox.window = sandbox;
  sandbox.window.addEventListener = () => {};
  sandbox.window.electronAPI = {
    reelsComposeWysiwyg: async (action) => {
      if (action === "probe-gpu") return { available: true, name: "Intel QSV ⚡", codec: "h264_qsv", cpuCores: 20 };
      return {};
    },
  };

  vm.runInNewContext(patchSrc, sandbox, { filename: "reels_flowcue_enhancements.js" });
  // Wait microtasks for probe-gpu promise
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const hooks = sandbox.window.__flowcueTestHooks;
  assert.strictEqual(typeof hooks.computeRecommendedReelsExportProfile, "function");
  assert.strictEqual(engineEl.value, "hardware", "First run should auto-upgrade precise -> hardware on QSV");
  assert.strictEqual(concEl.value, "2", "First run should auto-upgrade concurrency 1 -> 2 on 20-thread i9 QSV");
  assert.strictEqual(concRangeEl.value, "2", "Range slider should stay synced with concurrency input");
  assert.strictEqual(gpuCb.checked, true, "GPU checkbox should be checked");
  assert.strictEqual(exportDefaults["reels-export-engine"], "hardware", "Defaults baseline updated to suppress nagging confirm popup");
  assert.strictEqual(exportDefaults["reels-export-concurrency"], "2");
  assert.ok(updateUiCalled >= 1 && saveSettingsCalled >= 1);
  const badge = byId.get("flowcue-hw-accel-badge");
  assert.ok(badge && badge.textContent.includes("Intel QSV"), "Hardware badge should render");

  // Simulate user manually switching back to precise & concurrency=3; subsequent non-forced apply MUST respect user choice
  engineEl.value = "precise";
  concEl.value = "3";
  concRangeEl.value = "3";
  const secondRes = hooks.applyRecommendedReelsExportProfile(
    hooks.computeRecommendedReelsExportProfile({ available: true, name: "Intel QSV ⚡", codec: "h264_qsv" }, 20),
    { force: false }
  );
  assert.strictEqual(secondRes.applied, false);
  assert.strictEqual(engineEl.value, "precise", "User manual engine choice must not be overwritten");
  assert.strictEqual(concEl.value, "3", "User manual concurrency choice must not be overwritten");

  // Clicking badge forces recommended optimal profile back
  badge.click();
  assert.strictEqual(engineEl.value, "hardware");
  assert.strictEqual(concEl.value, "2");
  assert.ok(toasts.some(t => t.includes("极速硬件")));

  // CPU-only profile checks
  const cpuLow = hooks.computeRecommendedReelsExportProfile({ available: false, name: "CPU" }, 8);
  assert.strictEqual(cpuLow.engine, "pipeline");
  assert.strictEqual(cpuLow.concurrency, 1);
  const cpuHigh = hooks.computeRecommendedReelsExportProfile({ available: false, name: "CPU" }, 16);
  assert.strictEqual(cpuHigh.engine, "pipeline");
  assert.strictEqual(cpuHigh.concurrency, 2);

  // 12. Live end-to-end FFmpeg smoke test with optimized QSV args (if bundled runtime FFmpeg exists)
  const runtimeFfmpeg = path.join(process.env.LOCALAPPDATA || "", "FlowCue", "runtime", "ffmpeg", "bin", "ffmpeg.exe");
  const runtimeFfprobe = path.join(process.env.LOCALAPPDATA || "", "FlowCue", "runtime", "ffmpeg", "bin", "ffprobe.exe");
  if (process.platform === "win32" && fs.existsSync(runtimeFfmpeg)) {
    const tmpOut = path.join(os.tmpdir(), `test_reels_hw_live_${Date.now()}.mp4`);
    const baseLiveArgs = [
      "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "320x480", "-framerate", "30", "-i", "pipe:0",
      "-an", "-vf", "scale=320:480:flags=lanczos",
      "-c:v", "h264_qsv", "-preset", "medium", "-b:v", "1M", "-pix_fmt", "yuv420p", "-frames:v", "5", tmpOut,
    ];
    const tunedLiveArgs = optimizer.optimizeFfmpegArgs(baseLiveArgs, { platform: "win32", activeCount: 1, cpuCount: 20 });
    const run = spawnSync(runtimeFfmpeg, tunedLiveArgs, {
      input: Buffer.alloc(320 * 480 * 4 * 5),
      timeout: 15000,
      stdio: ["pipe", "ignore", "pipe"],
    });
    assert.strictEqual(run.status, 0, `Live optimized QSV encode failed: ${String(run.stderr || "").slice(-300)}`);
    if (fs.existsSync(runtimeFfprobe)) {
      const pr = spawnSync(runtimeFfprobe, [
        "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,pix_fmt,nb_frames", "-of", "json", tmpOut,
      ], { encoding: "utf8" });
      const info = JSON.parse(pr.stdout || "{}");
      const st = (info.streams || [])[0] || {};
      assert.strictEqual(st.codec_name, "h264");
      assert.strictEqual(st.pix_fmt, "yuv420p", "Decoded stream from QSV nv12 MUST remain standard yuv420p");
    }
    try { fs.unlinkSync(tmpOut); } catch (_) {}
    console.log("  [live] Optimized h264_qsv encode + ffprobe standard yuv420p verified!");
  }

  console.log("PASS: test_reels_hw_accel.js (all assertions passed!)");
}

runTests().catch((err) => {
  console.error("FAIL: test_reels_hw_accel.js", err);
  process.exit(1);
});
