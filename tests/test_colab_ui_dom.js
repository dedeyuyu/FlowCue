// Automated regression tests for FlowCue Colab browser bridge & isolation fixes
// Covers:
//   1. colab-ui.js: #fc_pid capture, transient #create=true page_ready=false -> true, RPC dispatch WITHOUT type:"rpc_request"
//   2. colab-ui.js: Shadow-DOM + Closure mousedown GPU selection (colab_select_gpu)
//   3. colab-ui.js: colab_deploy_and_run via cross-origin postMessage (with origin/URL/token validation), DOM fallback, and error fast-fail
//   4. flow-proxy.js: skips Object.prototype.hasOwnProperty / fetch hooks on colab.research.google.com
//   5. content-isolated.js: skips Flow purple FAB injection on colab.research.google.com

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const EXT_DIR = path.resolve(__dirname, "..", "extension");
const COLAB_UI_SRC = fs.readFileSync(path.join(EXT_DIR, "injects", "colab-ui.js"), "utf8");
const FLOW_PROXY_SRC = fs.readFileSync(path.join(EXT_DIR, "injects", "flow-proxy.js"), "utf8");
const ISOLATED_SRC = fs.readFileSync(path.join(EXT_DIR, "content-isolated.js"), "utf8");

function createFakeElement(tag, attrs = {}, text = "") {
  const el = {
    tagName: String(tag || "DIV").toUpperCase(),
    id: attrs.id || "",
    className: attrs.className || "",
    textContent: text,
    disabled: Boolean(attrs.disabled),
    isConnected: true,
    _attrs: { ...attrs },
    _children: [],
    _listeners: {},
    shadowRoot: null,
    style: {},
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null;
    },
    setAttribute(k, v) {
      this._attrs[k] = String(v);
      if (k === "id") this.id = String(v);
      if (k === "class") this.className = String(v);
    },
    appendChild(child) {
      this._children.push(child);
      child.parentElement = this;
      return child;
    },
    addEventListener(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
    },
    dispatchEvent(ev) {
      const fns = this._listeners[ev.type] || [];
      for (const fn of fns) fn(ev);
      return true;
    },
    click() {
      this.clicked = (this.clicked || 0) + 1;
      this.dispatchEvent({ type: "click", target: this });
      if (typeof this.onclick === "function") this.onclick({ type: "click", target: this });
    },
    focus() { this.focused = true; },
    scrollIntoView() {},
    getBoundingClientRect() { return { left: 10, top: 10, width: 100, height: 30 }; },
    matches(sel) {
      return matchesSelector(this, sel);
    },
    querySelectorAll(sel) {
      const res = [];
      const walk = (node) => {
        for (const c of (node._children || [])) {
          if (matchesSelector(c, sel)) res.push(c);
          walk(c);
        }
      };
      walk(this);
      return res;
    },
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    },
  };
  return el;
}

function matchesSingle(el, part) {
  const p = part.trim();
  if (!p) return false;
  if (p === "*") return true;
  if (p.includes(" ")) {
    const tokens = p.split(/\s+/);
    const last = tokens[tokens.length - 1];
    if (!matchesSingle(el, last)) return false;
    let cur = el.parentElement;
    for (let i = tokens.length - 2; i >= 0; i--) {
      while (cur && !matchesSingle(cur, tokens[i])) cur = cur.parentElement;
      if (!cur) return false;
      cur = cur.parentElement;
    }
    return true;
  }
  const tagM = p.match(/^([a-zA-Z0-9_-]+)/);
  if (tagM && !p.startsWith(".") && !p.startsWith("#") && !p.startsWith("[")) {
    if (el.tagName.toLowerCase() !== tagM[1].toLowerCase()) return false;
  }
  const idMatches = [...p.matchAll(/#([a-zA-Z0-9_-]+)/g)];
  for (const m of idMatches) {
    if (el.id !== m[1]) return false;
  }
  const clsMatches = [...p.matchAll(/\.([a-zA-Z0-9_-]+)/g)];
  for (const m of clsMatches) {
    const clsList = String(el.className || "").split(/\s+/);
    if (!clsList.includes(m[1])) return false;
  }
  const attrMatches = [...p.matchAll(/\[([^\]=*~^$|]+)(?:(\*?=)['"]?([^'"\]]+)['"]?(?:\s+i)?)?\]/g)];
  for (const m of attrMatches) {
    const attrName = m[1].trim();
    const op = m[2];
    const val = m[3];
    const actual = el.getAttribute(attrName);
    if (actual === null || actual === undefined) return false;
    if (op === "=" && String(actual) !== val) return false;
    if (op === "*=" && !String(actual).toLowerCase().includes(val.toLowerCase())) return false;
  }
  return true;
}

function matchesSelector(el, selector) {
  return String(selector || "").split(",").some((part) => matchesSingle(el, part));
}

function makeColabHarness(initialUrl) {
  const parsed = new URL(initialUrl);
  const locationObj = {
    href: initialUrl,
    hostname: parsed.hostname,
    origin: parsed.origin,
    pathname: parsed.pathname,
    hash: parsed.hash,
  };
  const msgListeners = [];
  const docBody = createFakeElement("body");
  const docRoot = createFakeElement("html");
  docRoot.appendChild(docBody);

  const wsSent = [];
  let activeWsId = null;

  const monacoModels = [];
  const windowObj = {
    location: locationObj,
    navigator: {},
    addEventListener(type, fn) {
      if (type === "message") msgListeners.push(fn);
    },
    removeEventListener(type, fn) {
      const idx = msgListeners.indexOf(fn);
      if (idx >= 0) msgListeners.splice(idx, 1);
    },
    getComputedStyle() {
      return { display: "block", visibility: "visible", opacity: "1" };
    },
    postMessage(data, origin) {
      // Simulate content-isolated.js bridge responses synchronously/microtask
      if (data && data.sender === "flow-main" && data.callbackId) {
        const action = data.payload && data.payload.action;
        let resp = { ok: true };
        if (action === "getInstanceInfo") {
          resp = { instance_id: "FC-COLAB1", instance_name: "Ultra1", browser_session: "sess_1" };
        }
        setTimeout(() => {
          emitMessage({ source: windowObj, origin: locationObj.origin, data: { sender: "flow-isolated", callbackId: data.callbackId, response: resp } });
        }, 1);
      } else if (data && data.sender === "flow-main-ws") {
        if (data.op === "open") {
          activeWsId = data.id;
          setTimeout(() => {
            emitMessage({ source: windowObj, origin: locationObj.origin, data: { sender: "flow-isolated-ws", id: data.id, event: "ack" } });
            emitMessage({ source: windowObj, origin: locationObj.origin, data: { sender: "flow-isolated-ws", id: data.id, event: "open" } });
          }, 2);
        } else if (data.op === "send") {
          wsSent.push(JSON.parse(data.data));
        }
      }
    },
    monaco: {
      editor: {
        getModels: () => monacoModels,
      },
    },
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  };
  windowObj.top = windowObj;
  windowObj.window = windowObj;

  function emitMessage(ev) {
    for (const fn of [...msgListeners]) fn(ev);
  }

  function pushWsFromServer(obj) {
    assert(activeWsId, "RelayWebSocket must be open before pushing server message");
    emitMessage({
      source: windowObj,
      origin: locationObj.origin,
      data: { sender: "flow-isolated-ws", id: activeWsId, event: "message", data: JSON.stringify(obj) },
    });
  }

  const documentObj = {
    readyState: "complete",
    body: docBody,
    documentElement: docRoot,
    createElement: (tag) => createFakeElement(tag),
    querySelectorAll: (sel) => docRoot.querySelectorAll(sel),
    querySelector: (sel) => docRoot.querySelector(sel),
    addEventListener() {},
  };

  const sandbox = {
    window: windowObj,
    self: windowObj,
    document: documentObj,
    location: locationObj,
    console: { log() {}, warn() {}, error() {} },
    URL,
    Date,
    Math,
    Set,
    Map,
    Promise,
    JSON,
    RegExp,
    Array,
    Object,
    String,
    Number,
    Boolean,
    Error,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    MouseEvent: function MouseEvent(type, opts) { return { type, ...(opts || {}) }; },
    PointerEvent: function PointerEvent(type, opts) { return { type, ...(opts || {}) }; },
    KeyboardEvent: function KeyboardEvent(type, opts) { return { type, ...(opts || {}) }; },
  };
  vm.createContext(sandbox);
  vm.runInContext(COLAB_UI_SRC, sandbox, { filename: "colab-ui.js" });

  return { windowObj, documentObj, docBody, locationObj, wsSent, monacoModels, emitMessage, pushWsFromServer };
}

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function test1_colabOnlineAndRpcAndGpu() {
  const h = makeColabHarness("https://colab.research.google.com/drive/1QlpjhQw0sqQVPoTza7qpVKKF21MyVfYl#fc_pid=71f5be115b71");
  await wait(30);

  const onlineMsg = h.wsSent.find((m) => m.type === "online");
  assert(onlineMsg, "colab-ui.js must send online message");
  assert.strictEqual(onlineMsg.platform, "colab");
  assert.strictEqual(onlineMsg.launch_profile_id, "71f5be115b71", "Must capture #fc_pid into launch_profile_id");
  assert.strictEqual(onlineMsg.page_ready, true);
  assert(!onlineMsg.url.includes("fc_pid"), "Clean URL must strip #fc_pid");

  // Build mock Colab notebook DOM: Closure runtime button + menu + Shadow DOM md-dialog
  const modelObj = { _v: "", getValue() { return this._v; }, setValue(v) { this._v = v; } };
  h.monacoModels.push(modelObj);

  const runtimeBtn = createFakeElement("div", { id: "runtime-menu-button", role: "menuitem" }, "代码执行程序");
  let menuOpened = false;
  runtimeBtn.addEventListener("mousedown", () => {
    if (menuOpened) return;
    menuOpened = true;
    const item = createFakeElement("div", { role: "menuitem", className: "goog-menuitem" }, "更改运行时类型");
    item.addEventListener("click", () => {
      const dlg = createFakeElement("md-dialog", { open: "" });
      const sr = createFakeElement("div");
      const radioA100 = createFakeElement("label", {}, "A100 GPU");
      const saveBtn = createFakeElement("md-filled-button", {}, "保存");
      sr.appendChild(radioA100);
      sr.appendChild(saveBtn);
      dlg.shadowRoot = sr;
      h.docBody.appendChild(dlg);
      h._radioA100 = radioA100;
      h._saveBtn = saveBtn;
    });
    h.docBody.appendChild(item);
  });
  h.docBody.appendChild(runtimeBtn);

  // Send standard PluginServer.send_rpc_action payload (NO type:"rpc_request"!)
  h.pushWsFromServer({ action: "colab_select_gpu", request_id: "cb_rpc_gpu_1", params: { gpu: "A100" } });

  for (let i = 0; i < 100; i++) {
    if (h.wsSent.some((m) => m.action === "colab_select_gpu_response")) break;
    await wait(50);
  }
  const gpuResp = h.wsSent.find((m) => m.action === "colab_select_gpu_response");
  assert(gpuResp, "colab-ui.js MUST answer PluginServer RPCs that omit type:'rpc_request'");
  assert.strictEqual(gpuResp.request_id, "cb_rpc_gpu_1");
  assert.strictEqual(gpuResp.success, true);
  assert.strictEqual(gpuResp.data.matched, true);
  assert.strictEqual(gpuResp.data.saved, true);
  assert(h._radioA100.clicked >= 1, "Must click A100 radio inside Shadow DOM dialog");
  assert(h._saveBtn.clicked >= 1, "Must click Save button inside Shadow DOM dialog");
  console.log("PASS - JS Test 1: colab-ui.js #fc_pid capture, RPC without type:'rpc_request', Shadow DOM GPU selection");
}

async function test2_transientCreateRedirectPage() {
  const h = makeColabHarness("https://colab.research.google.com/#create=true&fc_pid=abc12345");
  await wait(30);
  const firstOnline = h.wsSent.find((m) => m.type === "online");
  assert(firstOnline, "Should send initial online on #create=true");
  assert.strictEqual(firstOnline.launch_profile_id, "abc12345");
  assert.strictEqual(firstOnline.page_ready, false, "Transient #create=true page must report page_ready=false");

  // Simulate SPA navigation to created notebook
  h.locationObj.pathname = "/drive/999newNotebook";
  h.locationObj.hash = "";
  h.locationObj.href = "https://colab.research.google.com/drive/999newNotebook";
  await wait(650);
  const readyOnline = h.wsSent.filter((m) => m.type === "online").slice(-1)[0];
  assert.strictEqual(readyOnline.page_ready, true, "Must flip page_ready=true once notebook URL opens");
  console.log("PASS - JS Test 2: colab-ui.js transient #create=true page_ready guard");
}

async function test3_deployAndRunPostMessageAndDomAndSecurity() {
  const h = makeColabHarness("https://colab.research.google.com/drive/nb2#fc_pid=pid99999");
  await wait(30);

  const modelObj = { _v: "", getValue() { return this._v; }, setValue(v) { this._v = v; } };
  h.monacoModels.push(modelObj);
  h.docBody.appendChild(createFakeElement("div", { id: "runtime-menu-button" }, "Runtime"));
  const runHost = createFakeElement("colab-run-button", {});
  const runShadow = createFakeElement("div");
  const runInner = createFakeElement("button", { id: "run-button" }, "Run");
  runShadow.appendChild(runInner);
  runHost.shadowRoot = runShadow;
  h.docBody.appendChild(runHost);

  const expectedTok = "tok_expected_1234567890abcdef";
  h.pushWsFromServer({
    action: "colab_deploy_and_run",
    request_id: "cb_rpc_dep_1",
    params: { code: "print('deploy')", timeout_sec: 30, expected_token: expectedTok },
  });

  await wait(650);
  assert.strictEqual(modelObj._v, "print('deploy')", "Must inject code into Monaco model");
  assert(runInner.clicked >= 1, "Must click inner button inside Shadow DOM colab-run-button");

  // 1) Untrusted origin -> must be IGNORED
  h.emitMessage({
    origin: "https://evil.example.com",
    source: {},
    data: { type: "flowcue_colab_ready", bridge_url: "https://spoof.trycloudflare.com", bridge_token: expectedTok },
  });
  // 2) Trusted origin but non-trycloudflare URL -> must be IGNORED
  h.emitMessage({
    origin: "https://abc-colab.googleusercontent.com",
    source: {},
    data: { type: "flowcue_colab_ready", bridge_url: "https://attacker.com", bridge_token: expectedTok },
  });
  // 3) Trusted origin + valid URL but wrong token -> must be IGNORED
  h.emitMessage({
    origin: "https://abc-colab.googleusercontent.com",
    source: {},
    data: { type: "flowcue_colab_ready", bridge_url: "https://old-cell.trycloudflare.com", bridge_token: "wrong_token_999999" },
  });
  await wait(120);
  assert(!h.wsSent.some((m) => m.action === "colab_deploy_and_run_response"), "Spoofed/mismatched postMessage must be rejected");

  // 4) Valid Colab output iframe postMessage -> must succeed immediately on next poll!
  h.emitMessage({
    origin: "https://abc-colab.googleusercontent.com",
    source: {},
    data: {
      type: "flowcue_colab_ready",
      bridge_url: "https://good-node-42.trycloudflare.com/",
      bridge_token: expectedTok,
      profile: "r2v_bf16",
      gpu: "NVIDIA A100-SXM4-40GB",
    },
  });

  for (let i = 0; i < 40; i++) {
    if (h.wsSent.some((m) => m.action === "colab_deploy_and_run_response")) break;
    await wait(100);
  }
  const depResp = h.wsSent.find((m) => m.action === "colab_deploy_and_run_response");
  assert(depResp && depResp.success === true, "Valid postMessage must resolve colab_deploy_and_run");
  assert.strictEqual(depResp.data.bridge_url, "https://good-node-42.trycloudflare.com");
  assert.strictEqual(depResp.data.bridge_token, expectedTok);
  assert.strictEqual(depResp.data.source, "output_postmessage");

  // 5) Error fast-fail from sandboxed null-origin output iframe
  const errTok = "tok_err_9876543210abcdef";
  h.pushWsFromServer({
    action: "colab_deploy_and_run",
    request_id: "cb_rpc_dep_err",
    params: { code: "raise RuntimeError('oom')", timeout_sec: 30, expected_token: errTok },
  });
  await wait(650);
  h.emitMessage({
    origin: "null",
    source: {},
    data: { type: "flowcue_colab_error", bridge_token: errTok, error: "ComfyUI 8188 failed to start" },
  });
  for (let i = 0; i < 40; i++) {
    if (h.wsSent.some((m) => m.request_id === "cb_rpc_dep_err")) break;
    await wait(100);
  }
  const errResp = h.wsSent.find((m) => m.request_id === "cb_rpc_dep_err");
  assert(errResp && errResp.success === false && errResp.error.includes("ComfyUI 8188 failed"), "Error postMessage must fail fast");

  // 6) DOM output fallback when postMessage is unavailable
  const domTok = "tok_dom_1122334455667788";
  h.pushWsFromServer({
    action: "colab_deploy_and_run",
    request_id: "cb_rpc_dep_dom",
    params: { code: "print('dom')", timeout_sec: 30, expected_token: domTok },
  });
  await wait(650);
  const outEl = createFakeElement(
    "pre",
    { className: "output_area" },
    `FLOWCUE_COLAB_READY|BRIDGE_URL=https://dom-fallback.trycloudflare.com|BRIDGE_TOKEN=${domTok}|PROFILE=r2v_bf16`
  );
  h.docBody.appendChild(outEl);
  for (let i = 0; i < 40; i++) {
    if (h.wsSent.some((m) => m.request_id === "cb_rpc_dep_dom")) break;
    await wait(100);
  }
  const domResp = h.wsSent.find((m) => m.request_id === "cb_rpc_dep_dom");
  assert(domResp && domResp.success === true && domResp.data.source === "dom_output", "DOM fallback must resolve colab_deploy_and_run");
  assert.strictEqual(domResp.data.bridge_url, "https://dom-fallback.trycloudflare.com");

  console.log("PASS - JS Test 3: colab_deploy_and_run postMessage security + fast-fail + DOM fallback");
}

function test4_flowProxySkipsColabHooks() {
  const origFetch = () => Promise.resolve({});
  const origHasOwn = Object.prototype.hasOwnProperty;
  const locationObj = {
    href: "https://colab.research.google.com/drive/123",
    hostname: "colab.research.google.com",
    origin: "https://colab.research.google.com",
  };
  const windowObj = {
    location: locationObj,
    fetch: origFetch,
    navigator: {},
    addEventListener() {},
    postMessage() {},
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  };
  windowObj.window = windowObj;
  windowObj.top = windowObj;
  const sandbox = {
    window: windowObj,
    self: windowObj,
    document: { addEventListener() {}, visibilityState: "visible" },
    location: locationObj,
    navigator: windowObj.navigator,
    fetch: origFetch,
    console: { log() {}, warn() {}, error() {} },
    Object,
    Promise,
    Date,
    Map,
    Set,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  };
  vm.createContext(sandbox);
  vm.runInContext(FLOW_PROXY_SRC, sandbox, { filename: "flow-proxy.js" });

  assert.strictEqual(windowObj.fetch, origFetch, "flow-proxy.js must NOT hook fetch on colab.research.google.com");
  assert.strictEqual(sandbox.Object.prototype.hasOwnProperty, origHasOwn, "flow-proxy.js must NOT hook Object.prototype.hasOwnProperty on Colab");
  assert.strictEqual(typeof windowObj.__flowSetKeepAwake, "function", "flow-proxy.js should still expose keep-awake engine on Colab");
  console.log("PASS - JS Test 4: flow-proxy.js skips Flow hooks on colab.research.google.com");
}

function test5_contentIsolatedSkipsFlowFabOnColab() {
  assert(
    ISOLATED_SRC.includes('h === "colab.research.google.com"') && ISOLATED_SRC.includes('_isCustomUiHost'),
    "content-isolated.js must treat colab.research.google.com as a custom UI host so Flow FAB is not mounted"
  );
  console.log("PASS - JS Test 5: content-isolated.js skips Flow FAB on colab.research.google.com");
}

(async () => {
  try {
    await test1_colabOnlineAndRpcAndGpu();
    await test2_transientCreateRedirectPage();
    await test3_deployAndRunPostMessageAndDomAndSecurity();
    test4_flowProxySkipsColabHooks();
    test5_contentIsolatedSkipsFlowFabOnColab();
    console.log("\nALL COLAB JS BRIDGE TESTS PASSED.");
    process.exit(0);
  } catch (err) {
    console.error("TEST FAILED:", err);
    process.exit(1);
  }
})();
