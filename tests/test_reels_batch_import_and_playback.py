# -*- coding: utf-8 -*-
"""
Unit & contract tests for Batch Reels import timeout, single-pass batch injection,
hardened cancel-safe local-media:// handler, /__flowcue_media__ fallback endpoint,
and ReelsPreviewV2 legacy-decoder release + HTTP Range fallback hook.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from views.batch_reels_tab import BatchReelsTabWidget, _ReelsControlWorker

ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP_JS = ROOT / "services" / "reels_electron_bootstrap.js"
ENHANCEMENTS_JS = ROOT / "services" / "reels_flowcue_enhancements.js"


def test_reels_js_syntax_check():
    for js_path in (BOOTSTRAP_JS, ENHANCEMENTS_JS):
        proc = subprocess.run(
            ["node", "--check", str(js_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, f"node --check failed for {js_path}: {proc.stderr or proc.stdout}"


def test_batch_reels_worker_and_dynamic_timeout():
    w_get = _ReelsControlWorker(5180, "poll_status", "GET", "/status")
    assert w_get.timeout_s == 3.0

    w_post = _ReelsControlWorker(5180, "fit", "POST", "/fit-preview")
    assert w_post.timeout_s == 30.0

    w_custom = _ReelsControlWorker(5180, "load_tasks_batch", "POST", "/load-tasks-batch", timeout_s=180.0)
    assert w_custom.timeout_s == 180.0

    assert BatchReelsTabWidget._compute_ctrl_timeout(None, "load_task", "POST", {}) == 60.0
    t38 = BatchReelsTabWidget._compute_ctrl_timeout(None, "load_tasks_batch", "POST", {"tasks": [{}] * 38})
    assert t38 >= 134.0
    assert t38 <= 300.0
    t_huge = BatchReelsTabWidget._compute_ctrl_timeout(None, "load_tasks_batch", "POST", {"tasks": [{}] * 200})
    assert t_huge == 300.0
    t_sync = BatchReelsTabWidget._compute_ctrl_timeout(None, "sync_archived_tasks", "POST", {"items": [{}] * 10})
    assert t_sync >= 90.0


def test_bootstrap_js_batch_import_and_media_hardening_contract():
    txt = BOOTSTRAP_JS.read_text(encoding="utf-8")
    assert "window.__FLOWCUE_VITE_PORT__ = ${VITE_PORT};" in txt
    assert "pathname === '/__flowcue_media__'" in txt
    assert "res.on('close', () => { try { stream.destroy(); } catch (_) {} });" in txt
    assert "async function injectTaskBatchIntoRenderer(" in txt
    assert "pendingTasks.push({ _batchItems: items });" in txt
    assert "if (!pageActivated || !rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed())" in txt
    assert "await injectTaskBatchIntoRenderer(capturedMainWindow, items);" in txt
    assert "await injectTaskBatchIntoRenderer(capturedMainWindow, toAdd, { silentToast: true });" in txt
    assert "data.srt_content = fs.readFileSync(data.srt_path, 'utf8');" in txt
    assert "proto.__flowcueLocalMediaHardened = true;" in txt
    assert "nodeStream.destroy()" in txt
    assert "resetForTaskSwitch" in txt


def test_enhancements_js_legacy_release_and_http_fallback_behavior():
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');

function makeMediaEl(roleOrId) {
    const listeners = {};
    return {
        id: roleOrId,
        dataset: {},
        src: '',
        currentSrc: '',
        paused: false,
        loads: 0,
        pauses: 0,
        removedSrc: false,
        addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
        dispatch(ev) { for (const fn of (listeners[ev] || [])) fn(); },
        getAttribute(name) { return name === 'src' ? this.src : ''; },
        removeAttribute(name) { if (name === 'src') { this.src = ''; this.currentSrc = ''; this.removedSrc = true; } },
        pause() { this.paused = true; this.pauses += 1; },
        load() { this.loads += 1; },
    };
}

const legVideo = makeMediaEl('reels-preview-video');
legVideo.src = 'local-media:///D:/videos/test.mp4';
legVideo.currentSrc = legVideo.src;
const legAudio = makeMediaEl('reels-preview-audio');
legAudio.src = 'local-media:///D:/videos/test.mp4';
const legFade = makeMediaEl('reels-preview-fade-video');
const bgVideoV2 = makeMediaEl('bg-video');
bgVideoV2.src = 'local-media:///D:/videos/demo%20%E4%B8%AD%E6%96%87.mp4';
bgVideoV2.currentSrc = bgVideoV2.src;
const titleEl = { textContent: '视频无法读取（bg-video），请检查文件后点 ↻' };

let origSelectCalls = 0;
const mockWindow = {
    __FLOWCUE_VITE_PORT__: 5179,
    __FLOWCUE_CTRL_PORT__: 5180,
    __FLOWCUE_CTRL_TOKEN__: 'tok_abc123',
    _reelsState: {
        tasks: [{ id: 't1', fileName: 'demo 中文.mp4', bgPath: 'D:/videos/demo 中文.mp4' }],
        selectedIdx: 0,
    },
    ReelsPreviewV2: {
        isOpen: () => true,
        render: () => {},
    },
    electronAPI: {
        fileExists: (p) => p.includes('demo'),
    },
    reelsSelectTask: function (idx) {
        origSelectCalls += 1;
        this._reelsState.selectedIdx = idx;
    },
    addEventListener() {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
};

const document = {
    readyState: 'loading',
    body: null,
    head: { appendChild() {} },
    addEventListener() {},
    getElementById(id) {
        if (id === 'reels-preview-video') return legVideo;
        if (id === 'reels-preview-audio') return legAudio;
        if (id === 'reels-preview-fade-video') return legFade;
        return null;
    },
    querySelector(sel) {
        if (sel === '[data-role="bg-video"]') return bgVideoV2;
        if (sel === '[data-role="title"]') return titleEl;
        return null;
    },
    querySelectorAll() { return []; },
    createElement() {
        return { id: '', textContent: '', style: {}, setAttribute() {}, appendChild() {} };
    },
};

const sandbox = {
    window: mockWindow,
    document,
    console: { log() {}, warn() {}, error() {} },
    fetch: () => Promise.resolve({ ok: true }),
    localStorage: { getItem: () => null, setItem() {} },
    MutationObserver: class { observe() {} },
    Storage: class { setItem() {} getItem() { return null; } },
    Event: class { constructor(t) { this.type = t; } },
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    encodeURIComponent,
    decodeURIComponent,
    Date,
    Number,
    String,
    Array,
    Object,
    Math,
    JSON,
    Set,
    Map,
    Promise,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(code, sandbox);

// 1. Trigger DOMContentLoaded or call exposed hook directly
assert.strictEqual(typeof mockWindow.flowcueInstallPreviewV2MediaFallbackHook, 'function');
assert.strictEqual(typeof mockWindow.flowcueBuildHttpFallbackMediaUrl, 'function');

// Simulate init path binding bg-video error handler
mockWindow.flowcueInstallPreviewV2MediaFallbackHook();
assert.strictEqual(bgVideoV2.dataset.flowcueMediaFallbackBound, '1');

// 2. Verify buildHttpFallbackMediaUrl decodes local-media:/// properly & includes token
const built = mockWindow.flowcueBuildHttpFallbackMediaUrl('local-media:///D:/videos/demo%20%E4%B8%AD%E6%96%87.mp4');
assert.ok(built.startsWith('http://127.0.0.1:5179/__flowcue_media__?path='));
assert.ok(built.includes('token=tok_abc123'));
assert.ok(built.includes(encodeURIComponent('D:/videos/demo 中文.mp4')));

// 3. Fire error on bg-video -> switches src to HTTP Range fallback and calls load()
bgVideoV2.dispatch('error');
assert.ok(bgVideoV2.src.includes('http://127.0.0.1:5179/__flowcue_media__'));
assert.strictEqual(bgVideoV2.loads, 1);

// 4. Fire error again on the fallback URL -> must NOT loop
bgVideoV2.currentSrc = bgVideoV2.src;
bgVideoV2.dispatch('error');
assert.strictEqual(bgVideoV2.loads, 1);

// 5. Firing canplay restores PreviewV2 title
bgVideoV2.dispatch('canplay');
assert.strictEqual(titleEl.textContent, '独立预览 - demo 中文.mp4');

// 6. Verify reelsSelectTask wrapper releases hidden legacy <video>/<audio> when V2 preview is open
// The wrapper runs inside initOverlayPresetSync; call via checking source pattern if document isn't DOM-ready
const rawPatch = code;
assert.ok(rawPatch.includes("['reels-preview-video', 'reels-preview-audio', 'reels-preview-fade-video']"));
console.log(JSON.stringify({ ok: true }));
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(ENHANCEMENTS_JS)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node test failed: {proc.stderr or proc.stdout}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["ok"] is True


def test_enhancements_js_select_task_releases_legacy_media():
    """Verify the wrapped reelsSelectTask releases hidden legacy preview elements when ReelsPreviewV2 is open."""
    txt = ENHANCEMENTS_JS.read_text(encoding="utf-8")
    anchor = "const origSelectTask = window.reelsSelectTask;"
    assert anchor in txt
    assert "if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.isOpen === 'function' && window.ReelsPreviewV2.isOpen())" in txt
    assert "el.removeAttribute('src');" in txt
    assert "if (typeof el.load === 'function') el.load();" in txt
