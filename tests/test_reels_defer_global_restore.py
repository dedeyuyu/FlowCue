# -*- coding: utf-8 -*-
"""Regression test: deferGlobal/restoreAllDeferred must never replace _renderTaskList etc. with noop."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP_JS = ROOT / "services" / "reels_electron_bootstrap.js"


def test_bootstrap_js_syntax():
    res = subprocess.run(["node", "--check", str(BOOTSTRAP_JS)], capture_output=True, text=True)
    assert res.returncode == 0, f"node --check failed:\n{res.stderr}\n{res.stdout}"


def test_single_load_task_calls_render_task_list():
    src = BOOTSTRAP_JS.read_text(encoding="utf-8")
    m = re.search(r"async function injectFlowCueTaskIntoRenderer\(.*?^async function injectTaskBatchIntoRenderer", src, re.S | re.M)
    assert m is not None
    body = m.group(0)
    assert "_renderTaskList()" in body
    assert "window._renderTaskList()" in body


def test_defer_global_restores_original_shared_and_lexical_bindings():
    src = BOOTSTRAP_JS.read_text(encoding="utf-8")
    start_idx = src.index("const noop = () => {};")
    end_marker = "deferGlobal('__flowcueBackupStorageNow');"
    end_idx = src.index(end_marker, start_idx) + len(end_marker)
    block = src[start_idx:end_idx]

    node_script = r"""
const vm = require('vm');
const assert = require('assert');

const calls = [];
const sandbox = {
  calls,
  console,
};
sandbox.window = sandbox;

vm.createContext(sandbox);

// Global function declarations share the same binding as window[name]
vm.runInContext(`
  function _renderTaskList() { calls.push('renderTaskList'); }
  function reelsSelectTask() { calls.push('selectTask'); }
  function reelsUpdatePreview() { calls.push('updatePreview'); }
  function reelsOnWorkModeChange() { calls.push('workMode'); }
  function _batchAutoSave() { calls.push('autoSave'); }
  function __flowcueBackupStorageNow() { calls.push('backupNow'); }
`, sandbox);

// Run two consecutive batch defer/restore cycles with a lexical let _renderBatchTable
const cycleCode = `
  let _renderBatchTable = function() { calls.push('renderBatchTable_lex'); };
  window._renderBatchTable = function() { calls.push('renderBatchTable_win'); };
  ${block}
  // During deferred window, all calls must be suppressed
  _renderTaskList();
  window._renderTaskList();
  reelsSelectTask();
  reelsUpdatePreview();
  _renderBatchTable();
  window._renderBatchTable();
  _batchAutoSave();
  __flowcueBackupStorageNow();
  assert.strictEqual(calls.length, 0, 'Calls should be deferred: ' + JSON.stringify(calls));
  restoreAllDeferred();

  // After restore, both bare and window calls must invoke the ORIGINAL functions
  _renderTaskList();
  window._renderTaskList();
  reelsSelectTask();
  reelsUpdatePreview();
  reelsOnWorkModeChange();
  _renderBatchTable();
  window._renderBatchTable();
  _batchAutoSave();
  __flowcueBackupStorageNow();
`;

sandbox.assert = assert;

// Cycle 1
vm.runInContext(`(() => { ${cycleCode} })()`, sandbox);
assert.deepStrictEqual(calls, [
  'renderTaskList',
  'renderTaskList',
  'selectTask',
  'updatePreview',
  'workMode',
  'renderBatchTable_lex',
  'renderBatchTable_win',
  'autoSave',
  'backupNow',
]);

// Cycle 2 (proves cycle 1 did not corrupt global bindings into noop)
calls.length = 0;
vm.runInContext(`(() => { ${cycleCode} })()`, sandbox);
assert.deepStrictEqual(calls, [
  'renderTaskList',
  'renderTaskList',
  'selectTask',
  'updatePreview',
  'workMode',
  'renderBatchTable_lex',
  'renderBatchTable_win',
  'autoSave',
  'backupNow',
]);
console.log('DEFER_GLOBAL_RESTORE_OK');
""".replace("${block}", block)

    res = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
    assert res.returncode == 0, f"node VM test failed:\n{res.stderr}\n{res.stdout}"
    assert "DEFER_GLOBAL_RESTORE_OK" in res.stdout
