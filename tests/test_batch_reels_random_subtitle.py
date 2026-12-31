# -*- coding: utf-8 -*-
"""
Tests for Batch Reels Subtitle Style Combos & Balanced Random Assignment:
  1. Live Node.js vm execution of services/reels_flowcue_enhancements.js:
     - Balanced random assignment math (exact/±1 distribution, zero repeat when N<=K,
       zero adjacent duplicates when K>=2, 1 preset edge case, 0 edge cases, true randomness)
     - Combo CRUD persistence (create 8/10 styles, rename, delete, active combo update)
     - Strict checked-only application (unchecked tasks & overlays/segments untouched,
       0 checked -> no-op, missing presets filtered & reported)
     - Visible #rbt-table row checkboxes vs hidden #reels-batch-table-overlay fallback
  2. Bootstrap persistence keys (LATEST_VALUE_KEYS, NOT PRESET_DICT_KEYS) & route check
  3. PyQt6 BatchReelsTabWidget button & dispatch check
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BOOTSTRAP_JS = ROOT / "services" / "reels_electron_bootstrap.js"
ENHANCEMENTS_JS = ROOT / "services" / "reels_flowcue_enhancements.js"


class TestBatchReelsRandomSubtitle(unittest.TestCase):
    def test_01_bootstrap_persistence_keys_and_route(self):
        src = BOOTSTRAP_JS.read_text(encoding="utf-8")
        # Both keys must exist in LATEST_VALUE_KEYS and renderer latestValueKeys, NOT PRESET_DICT_KEYS
        dict_start = src.index("const PRESET_DICT_KEYS = [")
        dict_end = src.index("];", dict_start)
        dict_block = src[dict_start:dict_end]
        self.assertNotIn("flowcue_subtitle_preset_combos", dict_block)
        self.assertNotIn("flowcue_subtitle_preset_active_combo", dict_block)

        lv_start = src.index("const LATEST_VALUE_KEYS = [")
        lv_end = src.index("];", lv_start)
        lv_block = src[lv_start:lv_end]
        self.assertIn("'flowcue_subtitle_preset_combos'", lv_block)
        self.assertIn("'flowcue_subtitle_preset_active_combo'", lv_block)

        rv_start = src.index("const latestValueKeys = new Set([")
        rv_end = src.index("]);", rv_start)
        rv_block = src[rv_start:rv_end]
        self.assertIn("'flowcue_subtitle_preset_combos'", rv_block)
        self.assertIn("'flowcue_subtitle_preset_active_combo'", rv_block)

        # Control route
        self.assertIn("pathname === '/open-random-subtitle-assign'", src)
        self.assertIn("window.flowcueOpenRandomSubtitleAssignModal()", src)

    def test_02_enhancements_js_node_vm_suite(self):
        node_script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[2];
const code = fs.readFileSync(jsPath, 'utf8');

function createMockElement(tag = 'div', props = {}) {
    const attrs = new Map();
    const listeners = {};
    const children = [];
    const el = {
        tagName: String(tag).toUpperCase(),
        nodeType: 1,
        id: props.id || '',
        className: props.className || '',
        dataset: { ...(props.dataset || {}) },
        style: { ...(props.style || {}) },
        hidden: !!props.hidden,
        checked: !!props.checked,
        value: props.value || '',
        textContent: props.textContent || '',
        innerHTML: '',
        parentElement: null,
        parentNode: null,
        children,
        classList: {
            add: () => {},
            remove: () => {},
            contains: (c) => String(el.className || '').split(/\s+/).includes(c),
            toggle: () => {},
        },
        setAttribute: (k, v) => attrs.set(k, String(v)),
        getAttribute: (k) => attrs.has(k) ? attrs.get(k) : null,
        appendChild: (ch) => { ch.parentElement = el; ch.parentNode = el; children.push(ch); return ch; },
        removeChild: (ch) => { const i = children.indexOf(ch); if (i >= 0) children.splice(i, 1); },
        insertBefore: (ch) => { ch.parentElement = el; ch.parentNode = el; children.push(ch); return ch; },
        insertAdjacentElement: () => {},
        replaceChildren: (...nodes) => { children.length = 0; nodes.forEach(n => el.appendChild(n)); },
        remove: () => {},
        addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
        removeEventListener: () => {},
        dispatchEvent: () => true,
        querySelector: (sel) => (props.querySelector ? props.querySelector(sel) : null),
        querySelectorAll: (sel) => (props.querySelectorAll ? props.querySelectorAll(sel) : []),
        closest: () => null,
        focus: () => {},
        select: () => {},
        blur: () => {},
    };
    return el;
}

class MockStorage {
    constructor() { this._map = new Map(); }
    getItem(k) { return this._map.has(String(k)) ? this._map.get(String(k)) : null; }
    setItem(k, v) { this._map.set(String(k), String(v)); }
    removeItem(k) { this._map.delete(String(k)); }
    clear() { this._map.clear(); }
}

function makeSandbox(presetNames) {
    const store = new MockStorage();
    const presetsMap = {};
    presetNames.forEach((n, i) => {
        presetsMap[n] = { color: `#ff00${String(i).padStart(2, '0')}`, strokeColor: '#000000' };
    });
    store.setItem('reels_subtitle_presets', JSON.stringify({ default: {}, presets: presetsMap, presetGroups: {} }));

    const elementsById = new Map();
    const bodyEl = createMockElement('body');
    const headEl = createMockElement('head');
    const doc = {
        body: bodyEl,
        head: headEl,
        documentElement: createMockElement('html'),
        activeElement: null,
        readyState: 'complete',
        createElement: (tag) => createMockElement(tag),
        createDocumentFragment: () => createMockElement('fragment'),
        getElementById: (id) => elementsById.get(id) || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener: () => {},
        removeEventListener: () => {},
    };

    const windowObj = {
        document: doc,
        localStorage: store,
        Storage: MockStorage,
        HTMLElement: function() {},
        HTMLInputElement: function() {},
        HTMLTextAreaElement: function() {},
        Event: function(t) { this.type = t; },
        MutationObserver: class { observe() {} disconnect() {} },
        navigator: { hardwareConcurrency: 8 },
        console,
        setTimeout,
        clearTimeout,
        setInterval: () => 0,
        clearInterval: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        getComputedStyle: (el) => ({ display: (el && el.style && el.style.display) || 'block', visibility: (el && el.style && el.style.visibility) || 'visible' }),
        __FLOWCUE_CTRL_PORT__: 0,
        __FLOWCUE_CTRL_TOKEN__: '',
        ReelsStyleEngine: {
            loadSubtitlePresets: () => JSON.parse(store.getItem('reels_subtitle_presets')),
            applySubtitlePreset: (name) => JSON.parse(JSON.stringify(presetsMap[name] || null)),
        },
        _reelsState: { tasks: [], selectedIdx: -1 },
        _getSelectedIndices: () => [],
        _applyBatchTableChanges: () => {},
        _renderTaskList: () => {},
        _renderBatchTable: () => {},
        reelsUpdatePreview: () => {},
        reelsSaveHistory: () => {},
        _batchAutoSave: () => {},
        showToast: () => {},
    };
    windowObj.window = windowObj;
    windowObj.self = windowObj;
    windowObj.globalThis = windowObj;

    const ctx = vm.createContext({
        window: windowObj,
        document: doc,
        localStorage: store,
        Storage: MockStorage,
        MutationObserver: windowObj.MutationObserver,
        Event: windowObj.Event,
        navigator: windowObj.navigator,
        console,
        setTimeout,
        clearTimeout,
        setInterval: () => 0,
        clearInterval: () => {},
        fetch: () => Promise.resolve({ json: () => Promise.resolve({}) }),
        URL,
        CSS: { escape: (s) => String(s) },
        Date,
        Math,
        JSON,
        Set,
        Map,
        Array,
        Object,
        Number,
        String,
        Boolean,
        RegExp,
        Error,
        Promise,
    });
    vm.runInContext(code, ctx, { filename: jsPath });
    return { window: windowObj, document: doc, store, elementsById };
}

function clone(v) { return JSON.parse(JSON.stringify(v)); }
function countDist(arr) {
    const m = {};
    for (const x of arr) m[x] = (m[x] || 0) + 1;
    return m;
}
function hasAdjacentDup(arr) {
    for (let i = 1; i < arr.length; i++) {
        if (arr[i] === arr[i - 1]) return true;
    }
    return false;
}

const presets10 = ['S1','S2','S3','S4','S5','S6','S7','S8','S9','S10'];
const presets8 = presets10.slice(0, 8);
const { window: win, store, elementsById } = makeSandbox(presets10);
const hooks = win.__flowcueTestHooks;
assert.ok(hooks, '__flowcueTestHooks missing');
assert.strictEqual(typeof hooks.buildBalancedRandomSubtitleAssignments, 'function');
assert.strictEqual(typeof hooks.applyRandomSubtitleComboToCheckedTasks, 'function');
assert.strictEqual(typeof hooks.openRandomSubtitleAssignModal, 'function');

// 1. 8 presets -> 16 tasks: exact 2 each, zero adjacent duplicates
const r16 = hooks.buildBalancedRandomSubtitleAssignments(presets8, 16);
assert.strictEqual(r16.length, 16);
const d16 = countDist(r16);
assert.strictEqual(Object.keys(d16).length, 8);
for (const p of presets8) assert.strictEqual(d16[p], 2, `Expected 2 for ${p}, got ${d16[p]}`);
assert.strictEqual(hasAdjacentDup(r16), false, 'Expected zero adjacent duplicates for 8->16');

// 2. 8 presets -> 20 tasks: counts strictly 2 or 3, max-min === 1, zero adjacent duplicates
const r20 = hooks.buildBalancedRandomSubtitleAssignments(presets8, 20);
assert.strictEqual(r20.length, 20);
const d20 = countDist(r20);
const counts20 = presets8.map(p => d20[p] || 0);
assert.strictEqual(Math.min(...counts20), 2);
assert.strictEqual(Math.max(...counts20), 3);
assert.strictEqual(hasAdjacentDup(r20), false, 'Expected zero adjacent duplicates for 8->20');

// 3. 10 presets -> 7 tasks: 7 distinct presets (max === 1)
const r7 = hooks.buildBalancedRandomSubtitleAssignments(presets10, 7);
assert.strictEqual(r7.length, 7);
assert.strictEqual(new Set(r7).size, 7);

// 4. 1 preset -> 5 tasks: no infinite loop, all 5 assigned
const r1 = clone(hooks.buildBalancedRandomSubtitleAssignments(['ONLY'], 5));
assert.deepStrictEqual(r1, ['ONLY', 'ONLY', 'ONLY', 'ONLY', 'ONLY']);

// 5. 0 presets or 0 tasks -> []
assert.deepStrictEqual(clone(hooks.buildBalancedRandomSubtitleAssignments([], 5)), []);
assert.deepStrictEqual(clone(hooks.buildBalancedRandomSubtitleAssignments(presets8, 0)), []);

// 6. Multiple runs produce different orderings (truly random)
const seenOrders = new Set();
for (let i = 0; i < 12; i++) {
    seenOrders.add(hooks.buildBalancedRandomSubtitleAssignments(presets8, 16).join(','));
}
assert.ok(seenOrders.size >= 3, `Expected varied random orders, got ${seenOrders.size}`);

// 7. Combo CRUD persistence
const c1 = hooks.saveSubtitlePresetCombo('常用8款', presets8, { avoidAdjacentDuplicate: true });
assert.strictEqual(c1.ok, true);
const c2 = hooks.saveSubtitlePresetCombo('十款全集', presets10, { avoidAdjacentDuplicate: true });
assert.strictEqual(c2.ok, true);
assert.strictEqual(hooks.getActiveSubtitlePresetCombo(), '十款全集');
const rawSaved = JSON.parse(store.getItem('flowcue_subtitle_preset_combos'));
assert.strictEqual(rawSaved['常用8款'].presets.length, 8);
assert.strictEqual(rawSaved['十款全集'].presets.length, 10);

const ren = hooks.renameSubtitlePresetCombo('十款全集', '精品10款');
assert.strictEqual(ren.ok, true);
assert.strictEqual(hooks.getActiveSubtitlePresetCombo(), '精品10款');
assert.strictEqual(Object.prototype.hasOwnProperty.call(hooks.loadSubtitlePresetCombos(), '十款全集'), false);

const del = hooks.deleteSubtitlePresetCombo('精品10款');
assert.strictEqual(del.ok, true);
assert.strictEqual(hooks.getActiveSubtitlePresetCombo(), '常用8款');
assert.strictEqual(Object.prototype.hasOwnProperty.call(hooks.loadSubtitlePresetCombos(), '精品10款'), false);

// 8. applyRandomSubtitleComboToCheckedTasks: only checked [1, 3, 4] change; overlays/segments untouched
function makeTasks() {
    return Array.from({ length: 6 }, (_, i) => ({
        id: `t${i}`,
        fileName: `task_${i}.mp4`,
        _subtitlePreset: `ORIG_${i}`,
        subtitleStyle: { color: `#00000${i}` },
        _overlayPresetName: `OV_${i}`,
        overlays: [{ id: `ov_${i}`, type: 'image', startTime: 0, endTime: 5 }],
        segments: [{ start: 0, end: 3, text: `line ${i}` }],
        duration: 60 + i,
    }));
}

win._reelsState = { tasks: makeTasks(), selectedIdx: 0 };
// 0 checked -> no-op, NEVER falls back to selectedIdx or all tasks
win._getSelectedIndices = () => [];
const resNone = hooks.applyRandomSubtitleComboToCheckedTasks('常用8款');
assert.strictEqual(resNone.ok, false);
assert.strictEqual(resNone.reason, 'no_checked_tasks');
assert.strictEqual(resNone.updatedCount, 0);
for (let i = 0; i < 6; i++) {
    assert.strictEqual(win._reelsState.tasks[i]._subtitlePreset, `ORIG_${i}`);
}

// Check ONLY [1, 3, 4]
win._getSelectedIndices = () => [1, 3, 4];
const resSome = hooks.applyRandomSubtitleComboToCheckedTasks('常用8款');
assert.strictEqual(resSome.ok, true);
assert.strictEqual(resSome.updatedCount, 3);
assert.strictEqual(resSome.uncheckedCount, 3);
const assignedSet = new Set();
for (const idx of [1, 3, 4]) {
    const t = win._reelsState.tasks[idx];
    assert.ok(presets8.includes(t._subtitlePreset), `Task ${idx} got ${t._subtitlePreset}`);
    assert.ok(t.subtitleStyle && t.subtitleStyle.color.startsWith('#ff00'));
    assignedSet.add(t._subtitlePreset);
}
assert.strictEqual(assignedSet.size, 3, '3 checked tasks with 8 styles must be distinct');
for (const idx of [0, 2, 5]) {
    const t = win._reelsState.tasks[idx];
    assert.strictEqual(t._subtitlePreset, `ORIG_${idx}`);
    assert.strictEqual(t.subtitleStyle.color, `#00000${idx}`);
}
for (let i = 0; i < 6; i++) {
    const t = win._reelsState.tasks[i];
    assert.strictEqual(t._overlayPresetName, `OV_${i}`);
    assert.deepStrictEqual(clone(t.overlays), [{ id: `ov_${i}`, type: 'image', startTime: 0, endTime: 5 }]);
    assert.deepStrictEqual(clone(t.segments), [{ start: 0, end: 3, text: `line ${i}` }]);
}

// 9. Combo with missing/deleted presets filters gracefully & reports missingPresets
hooks.saveSubtitlePresetCombo('含失效', ['S1', 'DELETED_A', 'S2', 'DELETED_B']);
win._reelsState = { tasks: makeTasks(), selectedIdx: -1 };
win._getSelectedIndices = () => [0, 2, 5];
const resMiss = hooks.applyRandomSubtitleComboToCheckedTasks('含失效');
assert.strictEqual(resMiss.ok, true);
assert.strictEqual(resMiss.updatedCount, 3);
assert.deepStrictEqual(clone(resMiss.missingPresets).sort(), ['DELETED_A', 'DELETED_B']);
for (const idx of [0, 2, 5]) {
    assert.ok(['S1', 'S2'].includes(win._reelsState.tasks[idx]._subtitlePreset));
}

// 10. Visible #rbt-table row checkboxes take priority; hidden overlay falls back to _getSelectedIndices()
const overlayEl = createMockElement('div', { id: 'reels-batch-table-overlay', style: { display: 'block' } });
const mkRow = (idx, checked) => {
    const cb = createMockElement('input', { checked });
    const tr = createMockElement('tr', {
        className: 'rbt-row',
        dataset: { idx: String(idx) },
        querySelector: (sel) => sel.includes('checkbox') || sel.includes('rbt-row-check') ? cb : null,
    });
    return tr;
};
const rbtRows = [mkRow(0, false), mkRow(1, true), mkRow(2, false), mkRow(3, false), mkRow(4, true), mkRow(5, false)];
const rbtTable = createMockElement('table', {
    id: 'rbt-table',
    style: { display: 'table' },
    querySelectorAll: (sel) => sel.includes('tr.rbt-row') ? rbtRows : [],
});
rbtTable.parentElement = overlayEl;
elementsById.set('reels-batch-table-overlay', overlayEl);
elementsById.set('rbt-table', rbtTable);
win._getSelectedIndices = () => [0, 5];

assert.deepStrictEqual(clone(hooks.getCheckedReelsTaskIndices()), [1, 4], 'Visible table checkboxes must win');

// Hide ancestor overlay -> must fall back to _getSelectedIndices()
overlayEl.style.display = 'none';
assert.deepStrictEqual(clone(hooks.getCheckedReelsTaskIndices()), [0, 5], 'Hidden overlay must not shadow _getSelectedIndices');

// 11. Real-world left-sidebar _exportSelected (41 tasks: 0..6 unchecked, 7..40 checked), Batch Table closed (_getSelectedIndices === [])
const sidebar41 = Array.from({ length: 41 }, (_, i) => ({
    id: `sb_${i}`,
    fileName: `sb_${i}.mp4`,
    _exportSelected: i >= 7,
    _subtitlePreset: `SB_ORIG_${i}`,
    subtitleStyle: { color: '#111111' },
    _overlayPresetName: `SB_OV_${i}`,
    overlays: [{ id: `sbov_${i}`, type: 'image', startTime: 0, endTime: 4 }],
    segments: [{ start: 0, end: 2, text: `sb ${i}` }],
}));
win._reelsState = { tasks: sidebar41, selectedIdx: 7 };
win._getSelectedIndices = () => [];
const expected34 = Array.from({ length: 34 }, (_, k) => k + 7);
assert.deepStrictEqual(clone(hooks.getCheckedReelsTaskIndices()), expected34, 'Must read 34 _exportSelected sidebar tasks');
assert.strictEqual(hooks.getCheckedReelsTaskSource(), '左侧任务列表');

hooks.saveSubtitlePresetCombo('常用10款', presets10, { avoidAdjacentDuplicate: true });
const res34 = hooks.applyRandomSubtitleComboToCheckedTasks('常用10款');
assert.strictEqual(res34.ok, true);
assert.strictEqual(res34.updatedCount, 34);
assert.strictEqual(res34.uncheckedCount, 7);
const counts34 = presets10.map(p => res34.distribution[p] || 0);
assert.strictEqual(Math.min(...counts34), 3);
assert.strictEqual(Math.max(...counts34), 4);
for (let i = 0; i < 7; i++) {
    assert.strictEqual(win._reelsState.tasks[i]._subtitlePreset, `SB_ORIG_${i}`, 'Unchecked sidebar task must stay unchanged');
}
for (let i = 7; i < 41; i++) {
    assert.ok(presets10.includes(win._reelsState.tasks[i]._subtitlePreset));
}
for (let i = 0; i < 41; i++) {
    assert.strictEqual(win._reelsState.tasks[i]._overlayPresetName, `SB_OV_${i}`);
    assert.deepStrictEqual(clone(win._reelsState.tasks[i].overlays), [{ id: `sbov_${i}`, type: 'image', startTime: 0, endTime: 4 }]);
}

// When #rbt-table IS visibly open, table row checkboxes still override _exportSelected
overlayEl.style.display = 'block';
assert.deepStrictEqual(clone(hooks.getCheckedReelsTaskIndices()), [1, 4], 'Visible #rbt-table must override _exportSelected');
assert.strictEqual(hooks.getCheckedReelsTaskSource(), '批量表格');
overlayEl.style.display = 'none';
assert.deepStrictEqual(clone(hooks.getCheckedReelsTaskIndices()), expected34, 'Hidden #rbt-table must return to _exportSelected');

// 12. All sidebar tasks unchecked (_exportSelected: false) -> returns [] and updates 0 tasks
const allUnchecked = Array.from({ length: 5 }, (_, i) => ({
    id: `u_${i}`,
    fileName: `u_${i}.mp4`,
    _exportSelected: false,
    _subtitlePreset: `U_ORIG_${i}`,
}));
win._reelsState = { tasks: allUnchecked, selectedIdx: 0 };
win._getSelectedIndices = () => [];
assert.deepStrictEqual(clone(hooks.getCheckedReelsTaskIndices()), []);
const resZero = hooks.applyRandomSubtitleComboToCheckedTasks('常用10款');
assert.strictEqual(resZero.ok, false);
assert.strictEqual(resZero.reason, 'no_checked_tasks');
assert.strictEqual(resZero.updatedCount, 0);
for (let i = 0; i < 5; i++) {
    assert.strictEqual(win._reelsState.tasks[i]._subtitlePreset, `U_ORIG_${i}`);
}

console.log('NODE_RANDOM_SUBTITLE_OK');
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(node_script)
            script_path = tf.name
        try:
            proc = subprocess.run(
                ["node", script_path, str(ENHANCEMENTS_JS)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            self.assertIn("NODE_RANDOM_SUBTITLE_OK", proc.stdout)
        finally:
            try:
                os.unlink(script_path)
            except OSError:
                pass

    def test_03_pyqt_button_and_ctrl_dispatch(self):
        from PyQt6.QtWidgets import QApplication
        from views.batch_reels_tab import BatchReelsTabWidget

        app = QApplication.instance() or QApplication([])
        tab = BatchReelsTabWidget()
        try:
            self.assertTrue(hasattr(tab, "btn_random_subtitle"))
            self.assertIn("随机字幕", tab.btn_random_subtitle.text())

            sent = []
            tab._send_ctrl_command = lambda action, method, endpoint, payload=None: sent.append(
                (action, method, endpoint, payload)
            )

            # Engine not ready -> must NOT send command
            with patch("views.batch_reels_tab.QMessageBox.information") as mock_info:
                tab._engine_ready = False
                tab.open_random_subtitle_assign_modal()
                self.assertEqual(sent, [])
                mock_info.assert_called_once()

            # Engine ready -> dispatches POST /open-random-subtitle-assign
            tab._is_process_alive = lambda: True
            tab._engine_ready = True
            tab.open_random_subtitle_assign_modal()
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0], "open_random_subtitle_assign")
            self.assertEqual(sent[0][1], "POST")
            self.assertEqual(sent[0][2], "/open-random-subtitle-assign")
        finally:
            tab.shutdown()
            tab.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
