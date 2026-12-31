/**
 * reels_flowcue_enhancements.js
 * FlowCue 专享增强补丁（在批量Reels渲染进程加载后注入，不破坏 VideoKit 原始源码）：
 *
 * 1. 嵌入式窗口键盘焦点同步与剪贴板增强（解决嵌入 PyQt 后点击输入框有竖杠但无法打字/粘贴的问题）
 * 2. 所有参数滑块自动配备可编辑数字输入框 + 鼠标点击聚焦（出现竖杠 |）后滑动滚轮上下微调数值
 * 3. 导出「⏱️ 自动调速/视频时长不超过3分钟（≤2分58秒）」增强：
 *    - 未超过 2分58秒（178.0s）原速导出；
 *    - 超过 2分58秒（178.0s）自动加速至 ≤2分58秒（177.5s），且视频、音频、核对的 SRT 字幕与逐词卡拉OK时间轴 100% 同步跳动，绝不串行
 * 4. 批量表格（Batch Table）支持直接选择每个任务的「字幕预设」与「覆层预设」，并支持通过复制/粘贴预设名称（Ctrl+C / Ctrl+V / 📋粘贴列）一键批量设置
 * 5. 字幕预设与覆层预设实时双保险自动备份（永不因更新软件丢失）
 */
(function () {
    if (window.__FLOWCUE_ENHANCEMENTS_LOADED__) return;
    window.__FLOWCUE_ENHANCEMENTS_LOADED__ = true;

    const VITE_PORT = Number(window.__FLOWCUE_VITE_PORT__) || 5179;
    const CTRL_PORT = window.__FLOWCUE_CTRL_PORT__ || 0;
    const CTRL_TOKEN = String(window.__FLOWCUE_CTRL_TOKEN__ || '');

    function buildCtrlHeaders() {
        const hdrs = { 'Content-Type': 'application/json' };
        if (CTRL_TOKEN) {
            hdrs['X-FlowCue-Ctrl-Token'] = CTRL_TOKEN;
        }
        return hdrs;
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 1. 嵌入式窗口 Win32 键盘焦点激活 + 输入框复制/粘贴/快捷键/右键菜单增强
    // ═══════════════════════════════════════════════════════════════════════
    let _lastFocusReqTime = 0;
    function requestNativeHwndFocus(force = false) {
        const now = Date.now();
        if (!force && now - _lastFocusReqTime < 120) return;
        _lastFocusReqTime = now;
        if (CTRL_PORT > 0) {
            fetch(`http://127.0.0.1:${CTRL_PORT}/focus-hwnd`, {
                method: 'POST',
                headers: buildCtrlHeaders(),
                body: '{}',
            }).catch(() => {});
        }
    }

    function isEditableElement(el) {
        if (!el || el === document.body || el === document.documentElement) return false;
        const tag = (el.tagName || '').toUpperCase();
        if (tag === 'INPUT') {
            const type = (el.type || 'text').toLowerCase();
            return !['button', 'checkbox', 'radio', 'submit', 'reset', 'file', 'image', 'hidden'].includes(type);
        }
        if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
        if (el.isContentEditable) return true;
        return false;
    }

    // 注入全局样式：彻底取消数字输入框的左右拉拽光标 (ew-resize)，统一为文本输入光标 (text)；
    // 并让批量表格列头的 📋粘贴 / 清空 按钮常驻高亮可见
    function injectEnhancementStyles() {
        if (document.getElementById('flowcue-enhancements-style')) return;
        const style = document.createElement('style');
        style.id = 'flowcue-enhancements-style';
        style.textContent = `
            input[type="number"],
            input.rop-input[type="number"],
            input.rop-num-readout,
            input.num-input,
            input.rbt-num-input,
            #reels-cv-x-val,
            #reels-cv-y-val,
            #reels-cv-scale-val {
                cursor: text !important;
            }
            #rbt-table thead th .rbt-th-paste,
            #rbt-table thead th .rbt-th-clear,
            #rbt-table thead th .flowcue-col-preset-paste,
            #rbt-table thead th .flowcue-col-preset-clear,
            #rbt-table thead th .flowcue-col-sub-random {
                opacity: 1 !important;
                pointer-events: auto !important;
            }
            .flowcue-under3min-banner {
                display: inline-flex;
                align-items: center;
                gap: 6px;
                padding: 3px 10px;
                border-radius: 6px;
                background: linear-gradient(135deg, rgba(16, 185, 129, 0.22), rgba(59, 130, 246, 0.22));
                border: 1px solid rgba(16, 185, 129, 0.55);
                color: #ecfdf5;
                font-size: 12px;
                font-weight: 700;
                cursor: pointer;
                user-select: none;
                white-space: nowrap;
            }
            .flowcue-under3min-banner:hover {
                border-color: #34d399;
                background: linear-gradient(135deg, rgba(16, 185, 129, 0.32), rgba(59, 130, 246, 0.32));
            }
        `;
        (document.head || document.documentElement).appendChild(style);
    }
    injectEnhancementStyles();

    // 禁用原版字幕数字输入框的左右拖拽初始化函数
    window._initAllSubtitleNumberInputsDrag = function () {};

    // 当鼠标在 Reels 窗口按下或聚焦输入框时，立即通知主进程与 Win32 抢回键盘焦点；
    // 同时对于所有数字参数输入框，拦截原版的 pointerdown/mousedown 左右拉拽 (ew-resize) 处理器，
    // 改为单击直接聚焦（出现竖杠 |），之后直接滚动鼠标滚轮即可上下调节！
    window.addEventListener('pointerdown', (e) => {
        const target = e.target;
        const editable = isEditableElement(target) || !!(target && target.closest && target.closest('input, textarea, select, [contenteditable="true"], .rbt-table'));
        requestNativeHwndFocus(editable);

        if (target && isNumericParameterInput(target)) {
            target.style.cursor = 'text';
            if (document.body) document.body.style.cursor = '';
            // 阻止触发元素自身的 pointerdown 左右拖拽监听器（如 ReelsOverlayPanel 中的 scrub drag）
            e.stopPropagation();
            if (document.activeElement !== target) {
                try { target.focus(); } catch (_) {}
            }
            return;
        }

        if (editable && target && typeof target.focus === 'function') {
            setTimeout(() => {
                try { target.focus(); } catch (_) {}
            }, 0);
        }
    }, true);

    window.addEventListener('mousedown', (e) => {
        if (_ctxMenuEl && !_ctxMenuEl.contains(e.target)) {
            hideInputContextMenu();
        }
        const target = e.target;
        if (target && isNumericParameterInput(target)) {
            target.style.cursor = 'text';
            if (document.body) document.body.style.cursor = '';
            // 阻止触发元素自身的 mousedown 左右拖拽监听器（如 batch-reels.js 中的字幕/水印/内容视频 scrub drag）
            e.stopPropagation();
            if (document.activeElement !== target) {
                try { target.focus(); } catch (_) {}
            }
        }
    }, true);

    window.addEventListener('focusin', (e) => {
        if (isEditableElement(e.target)) {
            requestNativeHwndFocus(true);
            if (isNumericParameterInput(e.target)) {
                e.target.style.cursor = 'text';
            }
        }
    }, true);

    // 辅助函数：向 <input> 或 <textarea> 光标处插入/替换文本并触发 input/change 事件
    function insertTextIntoInput(el, text) {
        if (!el || el.readOnly || el.disabled) return false;
        const str = String(text ?? '');
        const tag = (el.tagName || '').toUpperCase();
        if (tag === 'INPUT' || tag === 'TEXTAREA') {
            const type = (el.type || 'text').toLowerCase();
            if (type === 'number') {
                const cleaned = str.trim().replace(/[^\d.\-+]/g, '');
                if (cleaned !== '') {
                    const nativeInputValueSetter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype,
                        'value'
                    )?.set;
                    if (nativeInputValueSetter) nativeInputValueSetter.call(el, cleaned);
                    else el.value = cleaned;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    return true;
                }
                return false;
            }
            let start = 0;
            let end = (el.value || '').length;
            try {
                if (typeof el.selectionStart === 'number') start = el.selectionStart;
                if (typeof el.selectionEnd === 'number') end = el.selectionEnd;
            } catch (_) {}
            const val = el.value || '';
            const nextVal = val.slice(0, start) + str + val.slice(end);
            const proto = tag === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
            const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
            if (setter) setter.call(el, nextVal);
            else el.value = nextVal;
            try {
                const caret = start + str.length;
                el.setSelectionRange(caret, caret);
            } catch (_) {}
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            return true;
        } else if (el.isContentEditable) {
            document.execCommand('insertText', false, str);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            return true;
        }
        return false;
    }

    function readClipboardTextSyncOrAsync() {
        try {
            if (window.require) {
                const { clipboard } = window.require('electron');
                if (clipboard && typeof clipboard.readText === 'function') {
                    return Promise.resolve(clipboard.readText() || '');
                }
            }
        } catch (_) {}
        if (navigator.clipboard && typeof navigator.clipboard.readText === 'function') {
            return navigator.clipboard.readText().catch(() => '');
        }
        return Promise.resolve('');
    }

    function writeClipboardTextSyncOrAsync(text) {
        const str = String(text ?? '');
        try {
            if (window.require) {
                const { clipboard } = window.require('electron');
                if (clipboard && typeof clipboard.writeText === 'function') {
                    clipboard.writeText(str);
                    return Promise.resolve(true);
                }
            }
        } catch (_) {}
        if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
            return navigator.clipboard.writeText(str).then(() => true).catch(() => false);
        }
        return Promise.resolve(false);
    }

    // 右键快捷菜单（支持在任何输入框或表格单元格上一键 粘贴 / 复制 / 剪切 / 全选）
    let _ctxMenuEl = null;
    function hideInputContextMenu() {
        if (_ctxMenuEl && _ctxMenuEl.parentNode) {
            _ctxMenuEl.parentNode.removeChild(_ctxMenuEl);
        }
        _ctxMenuEl = null;
    }

    window.addEventListener('contextmenu', (e) => {
        const target = e.target;
        if (!target) return;
        const inputEl = isEditableElement(target) ? target : (target.closest && target.closest('input, textarea, [contenteditable="true"]'));
        if (!inputEl) return;

        e.preventDefault();
        hideInputContextMenu();
        requestNativeHwndFocus(true);
        try { inputEl.focus(); } catch (_) {}

        const menu = document.createElement('div');
        menu.style.cssText = 'position:fixed;z-index:9999999;background:#1e1e2e;border:1px solid rgba(255,255,255,0.18);border-radius:6px;padding:4px 0;box-shadow:0 6px 20px rgba(0,0,0,0.55);min-width:130px;font-size:12px;color:#eee;user-select:none;';
        menu.style.left = Math.min(window.innerWidth - 150, e.clientX) + 'px';
        menu.style.top = Math.min(window.innerHeight - 140, e.clientY) + 'px';

        const items = [
            {
                label: '📋 粘贴 (Ctrl+V)',
                action: async () => {
                    const txt = await readClipboardTextSyncOrAsync();
                    if (txt !== '') {
                        if (inputEl.classList && inputEl.classList.contains('flowcue-tpl-name-input')) {
                            handleBatchPresetPasteOnInput(inputEl, txt);
                        } else {
                            insertTextIntoInput(inputEl, txt);
                        }
                    }
                }
            },
            {
                label: '📄 复制 (Ctrl+C)',
                action: async () => {
                    let sel = '';
                    try {
                        if (typeof inputEl.selectionStart === 'number' && inputEl.selectionStart !== inputEl.selectionEnd) {
                            sel = (inputEl.value || '').slice(inputEl.selectionStart, inputEl.selectionEnd);
                        }
                    } catch (_) {}
                    if (!sel) sel = inputEl.value || inputEl.textContent || '';
                    await writeClipboardTextSyncOrAsync(sel);
                }
            },
            {
                label: '✂️ 剪切 (Ctrl+X)',
                action: async () => {
                    let sel = '';
                    try {
                        if (typeof inputEl.selectionStart === 'number' && inputEl.selectionStart !== inputEl.selectionEnd) {
                            sel = (inputEl.value || '').slice(inputEl.selectionStart, inputEl.selectionEnd);
                            await writeClipboardTextSyncOrAsync(sel);
                            insertTextIntoInput(inputEl, '');
                            return;
                        }
                    } catch (_) {}
                    sel = inputEl.value || '';
                    await writeClipboardTextSyncOrAsync(sel);
                    inputEl.value = '';
                    inputEl.dispatchEvent(new Event('input', { bubbles: true }));
                    inputEl.dispatchEvent(new Event('change', { bubbles: true }));
                }
            },
            {
                label: '🔲 全选 (Ctrl+A)',
                action: () => {
                    try { inputEl.select(); } catch (_) {}
                }
            },
        ];

        items.forEach(item => {
            const row = document.createElement('div');
            row.textContent = item.label;
            row.style.cssText = 'padding:6px 12px;cursor:pointer;transition:background 0.12s;';
            row.addEventListener('mouseenter', () => { row.style.background = 'rgba(99,102,241,0.35)'; });
            row.addEventListener('mouseleave', () => { row.style.background = 'transparent'; });
            row.addEventListener('mousedown', (ev) => {
                ev.preventDefault();
                ev.stopPropagation();
                hideInputContextMenu();
                item.action();
            });
            menu.appendChild(row);
        });

        document.body.appendChild(menu);
        _ctxMenuEl = menu;
    }, true);

    // ═══════════════════════════════════════════════════════════════════════
    // 2. 所有参数均提供可输入数字框 + 点击聚焦显示竖杠(|)后滑动鼠标滚轮上下微调
    //    （进度条 input[type="range"] 本身禁用滚轮，只能鼠标拉拽；数字框点击后可滚轮调整）
    // ═══════════════════════════════════════════════════════════════════════
    function findPairedRangeForNumberInput(numInput) {
        if (!numInput) return null;
        if (numInput._pairedRange && numInput._pairedRange.isConnected) return numInput._pairedRange;
        const id = numInput.id || '';
        const dataLink = numInput.getAttribute('data-link');
        if (dataLink) {
            const linked = document.getElementById(dataLink);
            if (linked && linked.type === 'range') return linked;
        }
        if (id) {
            // 情况 A: <input type="range" data-link="xxx">
            const byDataLink = document.querySelector(`input[type="range"][data-link="${CSS.escape(id)}"]`);
            if (byDataLink) return byDataLink;
            // 情况 B: xxx-num <-> xxx-range
            if (id.endsWith('-num')) {
                const rangeId = id.slice(0, -4) + '-range';
                const byRangeId = document.getElementById(rangeId);
                if (byRangeId && byRangeId.type === 'range') return byRangeId;
            }
            // 情况 B2: xxx-val <-> xxx (如覆层面板 #rop-opacity-val <-> #rop-opacity, #rop-scale-val <-> #rop-scale)
            if (id.endsWith('-val')) {
                const baseId = id.slice(0, -4);
                const byBaseId = document.getElementById(baseId);
                if (byBaseId && byBaseId.type === 'range') return byBaseId;
            }
            if (id.endsWith('-val-num')) {
                const baseId = id.slice(0, -8);
                const byBaseId = document.getElementById(baseId);
                if (byBaseId && byBaseId.type === 'range') return byBaseId;
            }
        }
        // 情况 C: 同级容器内的 input[type="range"]
        // ⚠️ 仅当父容器是「1 个滑块 + 1 个数字框」的小组合（如 .rop-slider-combo / #rop-opacity-wrap）时才配对。
        // 旧逻辑直接 parent.querySelector('input[type="range"]')：覆层面板「变换」区的 .rop-grid 同时包含
        // 位置X / 位置Y / 宽高 / 旋转 等数字框以及嵌套在 #rop-opacity-wrap 内的「不透明」滑块，
        // 导致在 位置X/位置Y 上滚动滚轮时把「不透明」滑块当成了配对滑块，一起被修改（且 X/Y 被错误夹到 0~100）。
        const parent = numInput.parentElement;
        if (parent) {
            const sibRange = findUniqueRangeNumberPairRange(parent, numInput);
            if (sibRange) return sibRange;
        }
        return null;
    }

    // 判断一个 input 是否属于「可填数字/文本」的输入框（排除滑块、勾选框、按钮等）
    function isTextLikeNumberBox(el) {
        if (!el || (el.tagName || '').toUpperCase() !== 'INPUT') return false;
        const type = (el.type || 'text').toLowerCase();
        return type === 'number' || type === 'text';
    }

    // 若 container 内恰好只有 1 个滑块与 1 个数字框（且该数字框就是 numInput，或 numInput 未指定），返回该滑块
    function findUniqueRangeNumberPairRange(container, numInput = null) {
        if (!container || !container.querySelectorAll) return null;
        const ranges = container.querySelectorAll('input[type="range"]');
        if (ranges.length !== 1) return null;
        const boxes = Array.from(container.querySelectorAll('input')).filter(isTextLikeNumberBox);
        if (boxes.length !== 1) return null;
        if (numInput && boxes[0] !== numInput) return null;
        return ranges[0];
    }

    // 若滑块的父容器内恰好只有该滑块与 1 个数字框，返回该数字框（用于复用原生数字框，避免误配其他字段）
    function findUniqueSiblingNumberInputForRange(range) {
        const parent = range && range.parentElement;
        if (!parent) return null;
        const ranges = parent.querySelectorAll('input[type="range"]');
        if (ranges.length !== 1 || ranges[0] !== range) return null;
        const boxes = Array.from(parent.querySelectorAll('input[type="number"]'));
        return boxes.length === 1 ? boxes[0] : null;
    }

    function ensureAllRangeSlidersHaveNumberInput(root = document) {
        if (!root || !root.querySelectorAll) return;
        const ranges = root.querySelectorAll('input[type="range"]');
        ranges.forEach((range) => {
            if (range.dataset.flowcuePaired === '1') return;
            const id = range.id || '';
            const dataLink = range.getAttribute('data-link');
            if (dataLink && document.getElementById(dataLink)) {
                range.dataset.flowcuePaired = '1';
                return;
            }
            if (id.endsWith('-range')) {
                const numId = id.slice(0, -6) + '-num';
                if (document.getElementById(numId)) {
                    range.dataset.flowcuePaired = '1';
                    return;
                }
            }
            if (id) {
                const existingValInput = document.getElementById(id + '-val');
                if (existingValInput && existingValInput.tagName === 'INPUT') {
                    existingValInput._pairedRange = range;
                    range._pairedNum = existingValInput;
                    range.dataset.flowcuePaired = '1';
                    return;
                }
            }
            const parent = range.parentElement;
            if (!parent) return;
            // 仅复用「同一小组合容器内唯一」的数字框，防止把相邻其他参数（如 位置X）误当成该滑块的数字框
            const existingNum = findUniqueSiblingNumberInputForRange(range);
            if (existingNum) {
                existingNum._pairedRange = range;
                range._pairedNum = existingNum;
                range.dataset.flowcuePaired = '1';
                return;
            }

            // 查找是否带有只读 <span id="...-val"> 或 .rbt-voicevol-label
            let valSpan = null;
            if (id) {
                valSpan = document.getElementById(id + '-val') || parent.querySelector(`#${CSS.escape(id)}-val`);
            }
            if (!valSpan && parent.querySelectorAll('input[type="range"]').length === 1) {
                valSpan = parent.querySelector('.rbt-voicevol-label, span[id$="-val"]');
            }

            const numInput = document.createElement('input');
            numInput.type = 'number';
            numInput.className = 'num-input flowcue-auto-num-input';
            if (id) numInput.id = id + '-val-num';
            if (range.min !== '') numInput.min = range.min;
            if (range.max !== '') numInput.max = range.max;
            numInput.step = range.step && range.step !== 'any' ? range.step : '1';
            numInput.value = range.value;
            numInput.title = '鼠标单击确认聚焦后，直接滚动鼠标滚轮即可上下调节数值（也可直接输入数字）';
            numInput.style.cssText = 'width:54px;height:22px;padding:1px 4px;font-size:11px;background:rgba(0,0,0,0.35);color:#fff;border:1px solid rgba(255,255,255,0.18);border-radius:4px;text-align:center;box-sizing:border-box;cursor:text !important;';

            numInput._pairedRange = range;
            range._pairedNum = numInput;
            range.dataset.flowcuePaired = '1';

            if (valSpan) {
                valSpan.style.display = 'none';
                valSpan.insertAdjacentElement('afterend', numInput);
            } else {
                range.insertAdjacentElement('afterend', numInput);
            }

            // 双向同步
            range.addEventListener('input', () => {
                if (document.activeElement !== numInput) {
                    numInput.value = range.value;
                }
            });
            range.addEventListener('change', () => {
                if (document.activeElement !== numInput) {
                    numInput.value = range.value;
                }
            });

            const syncFromNum = (evtType) => {
                let v = parseFloat(numInput.value);
                if (Number.isNaN(v)) return;
                const minV = parseFloat(range.min);
                const maxV = parseFloat(range.max);
                if (!Number.isNaN(minV) && v < minV) v = minV;
                if (!Number.isNaN(maxV) && v > maxV) {
                    // 允许滑块扩展上限，避免手动输入超范围被强行截断
                    range.max = String(v);
                }
                range.value = String(v);
                if (valSpan) valSpan.textContent = String(v);
                range.dispatchEvent(new Event(evtType, { bubbles: true }));
            };
            numInput.addEventListener('input', () => syncFromNum('input'));
            numInput.addEventListener('change', () => syncFromNum('change'));
        });

        // 为所有数字输入框设置 text 光标和提示，移除原版 ew-resize 左右拉拽光标
        const numInputs = root.querySelectorAll('input[type="number"], input.rop-num-readout, #reels-cv-x-val, #reels-cv-y-val, #reels-cv-scale-val');
        numInputs.forEach((inp) => {
            inp.style.cursor = 'text';
            inp.title = '鼠标单击确认聚焦后，直接滚动鼠标滚轮即可上下调节数值（也可直接输入数字）';
        });
    }

    function isNumericParameterInput(el) {
        if (!el || (el.tagName || '').toUpperCase() !== 'INPUT') return false;
        if (el.readOnly || el.disabled) return false;
        const type = (el.type || 'text').toLowerCase();
        if (type === 'number') return true;
        if (el.classList.contains('rop-num-readout')) return true;
        if (el.id === 'reels-cv-x-val' || el.id === 'reels-cv-y-val' || el.id === 'reels-cv-scale-val') return true;
        if (type === 'text') {
            if (el.classList.contains('num-input') || el.classList.contains('rbt-num-input')) return true;
            if (findPairedRangeForNumberInput(el)) return true;
            const v = (el.value || '').trim();
            if (v !== '' && /^-?\d+(\.\d+)?$/.test(v) && (el.id.includes('trim') || el.id.includes('scale') || el.id.includes('dur') || el.id.includes('pos') || el.id.includes('crop') || el.id.includes('size'))) {
                return true;
            }
        }
        return false;
    }

    // 核心功能：
    // 1. 进度条 (input[type="range"]) 禁用鼠标滚轮调整（只能通过鼠标拉拽进度条），在其上滚动时面板正常滚动；
    // 2. 数字框（含进度条后面的数字框、字幕/覆层/内容视频数字框）在鼠标单击确认聚焦后，滚动鼠标滚轮直接上下调整数值！
    // 3. 只调整「已聚焦 且 鼠标正悬停在其上」的那个数字框：鼠标在其他位置（包括其他未聚焦的数字框）滚动时
    //    不拦截滚轮，面板正常滚动，绝不改动任何其他字段（修复：位置X/位置Y 上滚动时「不透明」也跟着变）。
    // 智能分级计算鼠标滚轮步长（+10 / +3 / +1）：
    // - 调整 1 几乎没啥变化的大数值参数（X/Y坐标位置、宽高尺寸、缩放%、移动速度等） → 每次滚轮 ±10
    // - 调整 1 变化不大的中等数值参数（字号/字体大小、边距、圆角、间距、旋转、透明度等） → 每次滚轮 ±3
    // - 整体较小、调整 1 就有明显变化的参数（描边粗细、边框粗细、阴影、字间距、行距等） → 每次滚轮 ±1（时间秒数保持小数步长）
    function findLabelTextForInput(el, pairedRange) {
        if (!el) return '';
        const parts = [];
        if (el.title) parts.push(el.title);
        if (pairedRange && pairedRange.title) parts.push(pairedRange.title);
        const checkPrevLabel = (node) => {
            if (!node) return;
            let prev = node.previousElementSibling;
            if (prev && prev.tagName === 'LABEL') {
                parts.push(prev.textContent || '');
            } else if (node.parentElement) {
                const pPrev = node.parentElement.previousElementSibling;
                if (pPrev && pPrev.tagName === 'LABEL') {
                    parts.push(pPrev.textContent || '');
                }
                const inParentLbl = node.parentElement.querySelector('label');
                if (inParentLbl) parts.push(inParentLbl.textContent || '');
            }
        };
        checkPrevLabel(el);
        if (pairedRange) checkPrevLabel(pairedRange);
        return parts.join(' ').trim();
    }

    function getSmartWheelStep(active, pairedRange) {
        const rawId = String(active.id || active.getAttribute('data-link') || pairedRange?.id || '').toLowerCase();
        const baseId = rawId.replace(/(-val-num|-num|-val|-range)$/i, '');
        const labelTxt = findLabelTextForInput(active, pairedRange);
        const combined = `${baseId} ${labelTxt}`.toLowerCase();

        // 0. 内容视频专属 X/Y 若有步长选择器则优先遵循，默认 10
        if (baseId === 'reels-cv-x' || baseId === 'reels-cv-y' || rawId === 'reels-cv-x-val' || rawId === 'reels-cv-y-val') {
            const stepSel = document.getElementById('reels-cv-step');
            return parseFloat(stepSel?.value || '10') || 10;
        }

        // 1. 时间/秒数/倍速等小数参数：保持原有的精细小数步长（如 0.1s / 0.05s）
        const isStrokeOrShadow = /(stroke-width|border-width|deco-thickness|shadow-blur|shadow-x|shadow-y|shadow-offset|描边|边框粗细|阴影)/i.test(combined);
        if (!isStrokeOrShadow) {
            const isTimeOrRate = /(^|-)(start|end|dur|duration|lead|trim|video-offset|transition-duration|flipper-duration|speed-rate|rate|delay|interval)($|-)/i.test(baseId) ||
                /(开始|结束|时长|秒|\(s\)|提前完成|切换间隔|起始秒)/i.test(labelTxt);
            if (isTimeOrRate) {
                const attrStep = parseFloat(active.step) || (pairedRange ? parseFloat(pairedRange.step) : NaN);
                if (Number.isFinite(attrStep) && attrStep > 0 && attrStep < 1) return attrStep;
                return 0.1;
            }
        }

        // 2. 第一档（±1）：整体较小、调整 1 就有明显变化的参数（如描边粗细、边框粗细、阴影模糊/偏移、字间距、行距、行数等）
        if (isStrokeOrShadow ||
            /(letterspacing|linespacing|letter-spacing|line-spacing|max-lines|flipper-lines|max-words|max-chars|字符间距|字间距|字距|行距|行间距|缩放行|每组显示|每行)/i.test(combined)) {
            return 1;
        }

        // 3. 第三档（±10）：调整 1 几乎没啥变化的大数值参数（X/Y轴位置与坐标偏移、宽高尺寸、长度、缩放%、移动速度等）
        if (/(^|-)(x|y|w|h|width|height|max-height|maxh|textw|override-w|override-h|card-x|card-y|card-width|card-height|offset-x|offset-y|from-x|from-y|to-x|to-y|start-x|start-y|end-x|end-y|final-y|start-offset|title-x|title-y|brush-x|brush-y|brush-w|brush-h|clamp-min-y|clamp-max-y|pos-x|pos-y|margin-v|sub-y|wm-x|wm-y|deco-length|scale|start-scale|end-scale|anim-speed|scroll-speed|glow-radius)($|-)/i.test(baseId) ||
            /(位置x|位置y|坐标|x偏移|y偏移|起点|终点|横向位置|纵向位置|垂直边距|宽度|高度|最大高度|最大高|边界高|笔刷宽|笔刷高|裁切x|裁切y|裁切宽|裁切高|换行宽|长度|缩放|移动速度|滚动速度|发光半径)/i.test(labelTxt)) {
            return 10;
        }

        // 4. 第二档（±3）：调整 1 变化不大的中等数值参数（字体大小/字号、边距/内距、间距、圆角、旋转、不透明度/透明度、模糊强度、羽化等）
        if (/(fontsize|font-size|min-fontsize|pad-top|pad-bottom|pad-left|pad-right|pad-h|padding|gap|radius|rotation|rotate|opacity|blur-amount|feather|solid|title-ratio|voicevol|bgmvol|volume)/i.test(baseId) ||
            /(字号|字体大小|最小字号|边距|内距|内边距|间距|距离|圆角|旋转|不透明|透明|模糊强度|羽化|实心度|标题宽度%|音量)/i.test(labelTxt)) {
            return 3;
        }

        // 5. 兜底规则：按控件的数值跨度 (max - min) 自动归入 10 / 3 / 1 三档
        let minV = parseFloat(active.min);
        if (Number.isNaN(minV) && pairedRange) minV = parseFloat(pairedRange.min);
        let maxV = parseFloat(active.max);
        if (Number.isNaN(maxV) && pairedRange) maxV = parseFloat(pairedRange.max);
        if (Number.isFinite(minV) && Number.isFinite(maxV)) {
            const span = Math.abs(maxV - minV);
            if (span >= 300) return 10;
            if (span >= 40) return 3;
        }
        return 1;
    }

    window.addEventListener('wheel', (e) => {
        const target = e.target;
        const active = document.activeElement;
        // 规则 1：如果鼠标在进度条 (input[type="range"]) 上滚动，严禁滚轮改变进度条数值（不阻止默认滚动，面板照常滚动）
        if (target && ((target.tagName === 'INPUT' && target.type === 'range') || (target.closest && target.closest('input[type="range"]')))) {
            if (active && active.tagName === 'INPUT' && active.type === 'range') {
                try { active.blur(); } catch (_) {}
            }
            e.stopPropagation();
            return;
        }
        if (active && active.tagName === 'INPUT' && active.type === 'range') {
            try { active.blur(); } catch (_) {}
            return;
        }

        // 规则 2：当数字输入框处于点击确认聚焦状态、且鼠标正悬停在它上面时，滚轮直接上下调节数字
        if (!active || !isNumericParameterInput(active)) return;
        const hoveringActive = target === active || (target && target.closest && target.closest('input') === active);
        if (!hoveringActive) return;
        e.preventDefault();
        e.stopPropagation();

        const pairedRange = findPairedRangeForNumberInput(active);
        const rawStep = getSmartWheelStep(active, pairedRange);

        // Shift 键 10 倍速调节，Alt 键 0.1 倍精细调节
        let step = rawStep;
        if (e.shiftKey) step = rawStep * 10;
        else if (e.altKey) step = rawStep * 0.1;

        const dir = e.deltaY < 0 ? 1 : -1;
        const rawStr = String(active.value || '').trim();
        const currentVal = (rawStr === 'center' || rawStr === '') ? 0 : parseFloat(rawStr);
        const baseVal = Number.isFinite(currentVal) ? currentVal : (parseFloat(active.min) || 0);
        let nextVal = baseVal + dir * step;

        let minVal = parseFloat(active.min);
        if (Number.isNaN(minVal) && pairedRange) minVal = parseFloat(pairedRange.min);
        let maxVal = parseFloat(active.max);
        if (Number.isNaN(maxVal) && pairedRange) maxVal = parseFloat(pairedRange.max);

        if (Number.isFinite(minVal) && nextVal < minVal) nextVal = minVal;
        if (Number.isFinite(maxVal) && nextVal > maxVal) nextVal = maxVal;

        // 保留合理小数位，消除浮点尾数误差
        const stepStr = String(step);
        const decimals = stepStr.includes('.') ? Math.min(4, stepStr.split('.')[1].length) : 0;
        const formatted = decimals > 0 ? Number(nextVal.toFixed(decimals)) : Math.round(nextVal);

        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
        if (setter) setter.call(active, String(formatted));
        else active.value = String(formatted);

        if (pairedRange) {
            pairedRange.value = String(formatted);
            pairedRange.dispatchEvent(new Event('input', { bubbles: true }));
            pairedRange.dispatchEvent(new Event('change', { bubbles: true }));
        }
        active.dispatchEvent(new Event('input', { bubbles: true }));
        active.dispatchEvent(new Event('change', { bubbles: true }));
    }, { passive: false, capture: true });

    // ═══════════════════════════════════════════════════════════════════════
    // 3. 导出「自动调速/视频时长不超过3分钟（≤2分58秒）」且核对的 SRT 字幕 100% 同步跳动
    //    并在「🚀 导出设置」标题栏、批量表格底部栏等显眼位置放置同步开关！
    // ═══════════════════════════════════════════════════════════════════════
    const FLOWCUE_TRIGGER_SECONDS = 178.0; // 2分58秒：不超过 2分58秒 则原始速度导出；超过 2分58秒 自动加速
    const FLOWCUE_TARGET_SECONDS  = 177.5; // 保证加速后视频时长低于且接近 2分58秒（177.5s <= 178.0s）

    function syncAllUnder3MinCheckboxes(checkedVal) {
        const mainCb = document.getElementById('reels-limit-under-3min');
        if (mainCb && mainCb.checked !== checkedVal) {
            mainCb.checked = checkedVal;
            mainCb.dispatchEvent(new Event('change', { bubbles: true }));
        }
        document.querySelectorAll('.flowcue-under3min-sync-cb').forEach((el) => {
            if (el.checked !== checkedVal) el.checked = checkedVal;
        });
        try {
            localStorage.setItem('flowcue_limit_under_3min', checkedVal ? '1' : '0');
        } catch (_) {}
    }

    window.flowcueSetLimitUnder3Min = function (checked) {
        syncAllUnder3MinCheckboxes(!!checked);
        return !!document.getElementById('reels-limit-under-3min')?.checked;
    };

    window.flowcueGetLimitUnder3Min = function () {
        return !!document.getElementById('reels-limit-under-3min')?.checked;
    };

    function updateUnder3MinCheckboxUI() {
        const cb = document.getElementById('reels-limit-under-3min');
        if (!cb) return;

        // 恢复上次持久化的勾选状态
        if (!cb.dataset.flowcueInitLoaded) {
            cb.dataset.flowcueInitLoaded = '1';
            const saved = localStorage.getItem('flowcue_limit_under_3min');
            if (saved === '1') cb.checked = true;
            cb.addEventListener('change', () => {
                syncAllUnder3MinCheckboxes(cb.checked);
            });
        }

        // 1. 默认展开底部「🚀 导出设置」折叠栏，让导出按钮与自动调速开关一目了然
        const exportDetails = cb.closest('details.nle-export-bar');
        if (exportDetails && !exportDetails.dataset.flowcueAutoOpened) {
            exportDetails.dataset.flowcueAutoOpened = '1';
            exportDetails.open = true;
        }

        // 2. 在「🚀 导出设置」的 <summary> 标题栏右侧直接放置一个常驻显眼的【⏱️ 自动调速 ≤2分58秒】开关
        if (exportDetails) {
            const summary = exportDetails.querySelector('summary');
            if (summary && !summary.querySelector('#flowcue-summary-under3min')) {
                const badge = document.createElement('label');
                badge.id = 'flowcue-summary-under3min';
                badge.className = 'flowcue-under3min-banner';
                badge.style.marginLeft = '12px';
                badge.title = '勾选后：导出时若视频 ≤ 2分58秒则原速导出；若超过 2分58秒，自动加速至 ≤ 2分58秒，且核对的 SRT 字幕同步跳动不串行';
                badge.innerHTML = `
                    <input type="checkbox" class="flowcue-under3min-sync-cb" ${cb.checked ? 'checked' : ''} style="margin:0;cursor:pointer;accent-color:#10b981;">
                    <span>⏱️ 自动调速/视频时长不超过3分钟 (≤2分58秒，SRT字幕同步)</span>
                `;
                badge.addEventListener('click', (e) => {
                    // 阻止点击开关时收起/展开 <details>
                    e.stopPropagation();
                });
                const syncInput = badge.querySelector('input');
                syncInput.addEventListener('change', () => {
                    syncAllUnder3MinCheckboxes(syncInput.checked);
                });
                summary.appendChild(badge);
            }
        }

        // 3. 在批量表格底部栏 (.rbt-footer) 也放置一个显眼的同步开关
        const rbtFooter = document.querySelector('#reels-batch-table-container .rbt-footer');
        if (rbtFooter && !rbtFooter.querySelector('#flowcue-rbt-under3min')) {
            const rbtBadge = document.createElement('label');
            rbtBadge.id = 'flowcue-rbt-under3min';
            rbtBadge.className = 'flowcue-under3min-banner';
            rbtBadge.style.marginRight = '10px';
            rbtBadge.title = '勾选后：导出时若视频 ≤ 2分58秒则原速导出；若超过 2分58秒，自动加速至 ≤ 2分58秒，且核对的 SRT 字幕同步跳动不串行';
            rbtBadge.innerHTML = `
                <input type="checkbox" class="flowcue-under3min-sync-cb" ${cb.checked ? 'checked' : ''} style="margin:0;cursor:pointer;accent-color:#10b981;">
                <span>⏱️ 自动调速/时长≤3分钟 (≤2分58秒，SRT同步)</span>
            `;
            const applyBtn = rbtFooter.querySelector('#rbt-apply-btn');
            if (applyBtn) {
                rbtFooter.insertBefore(rbtBadge, applyBtn);
            } else {
                rbtFooter.appendChild(rbtBadge);
            }
            const syncInput = rbtBadge.querySelector('input');
            syncInput.addEventListener('change', () => {
                syncAllUnder3MinCheckboxes(syncInput.checked);
            });
        }

        // 4. 高亮原版导出栏内部的复选框标签
        const label = cb.closest('label');
        if (label && !label.dataset.flowcueUpdated) {
            label.dataset.flowcueUpdated = '1';
            label.className = 'flowcue-under3min-banner';
            label.title = '勾选后：若视频时长 ≤ 2分58秒则按原始速度导出；若超过 2分58秒（178秒），自动调整播放速度使成片低于且接近 2分58秒，且核对的 SRT 字幕与逐词动画同步加速跳动，绝不串行。';
            const spans = label.querySelectorAll('span');
            if (spans.length > 0) {
                spans[spans.length - 1].textContent = '(>2分58秒自动加速至≤2分58秒，SRT字幕同步跳动)';
                spans[spans.length - 1].style.color = '#a7f3d0';
            }
            Array.from(label.childNodes).forEach((node) => {
                if (node.nodeType === Node.TEXT_NODE && node.textContent.includes('不超过三分钟')) {
                    node.textContent = ' ⏱️ 自动调速/视频时长不超过3分钟 ';
                }
            });
        }
    }

    function formatSrtTimeMs(ms) {
        const clamped = Math.max(0, Math.round(ms));
        const h = Math.floor(clamped / 3600000);
        const m = Math.floor((clamped % 3600000) / 60000);
        const s = Math.floor((clamped % 60000) / 1000);
        const milli = clamped % 1000;
        return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')},${String(milli).padStart(3, '0')}`;
    }

    function installUnder3MinSpeedScalingOverride() {
        if (typeof window._getOrProbeReelsMediaDuration !== 'function') return false;

        const flowcueApplyUnder3Min = async function ({
            task,
            workMode,
            bgPath,
            voiceSource,
            globalCustomDuration = 0,
            introPath = '',
            doMp4 = true,
            onLog = null,
        }) {
            if (!task) return { applied: false };

            // 1. 计算前置封面 + Hook 时长
            let coverDur = 0;
            if (doMp4 && task.cover && task.cover.enabled !== false) {
                const cDur = parseFloat(task.cover.duration || 0);
                if (Number.isFinite(cDur) && cDur > 0) coverDur = cDur;
            }

            let hookDur = 0;
            if (doMp4 && typeof _resolveTaskHookPath === 'function') {
                const finalHookPath = _resolveTaskHookPath(task, introPath);
                if (finalHookPath) {
                    const rawHookDur = await _getOrProbeReelsMediaDuration(finalHookPath);
                    if (rawHookDur > 0) {
                        let effectiveHookRaw = rawHookDur;
                        const hTrimS = task.hookTrimStart != null ? parseFloat(task.hookTrimStart) : 0;
                        const hTrimE = task.hookTrimEnd != null ? parseFloat(task.hookTrimEnd) : 0;
                        if (Number.isFinite(hTrimE) && Number.isFinite(hTrimS) && hTrimE > hTrimS && hTrimS >= 0) {
                            effectiveHookRaw = hTrimE - hTrimS;
                        } else if (Number.isFinite(hTrimS) && hTrimS > 0) {
                            effectiveHookRaw = Math.max(0, rawHookDur - hTrimS);
                        }
                        const hookSpeed = Math.max(0.1, parseFloat(task.hookSpeed) || 1.0);
                        const transOverlap = (task.hookTransition && task.hookTransition !== 'none')
                            ? Math.max(0, parseFloat(task.hookTransDuration) || 0.5)
                            : 0;
                        hookDur = Math.max(0, (effectiveHookRaw / hookSpeed) - transOverlap);
                    }
                }
            }
            const prefixDur = Math.max(0, coverDur + hookDur);

            // 2. 计算当前正片预计时长
            const baseBgDurScale = Number(task.bgDurScale) || 100;
            const baseAudioDurScale = (!task.audioPath)
                ? (Number(task.bgDurScale) || Number(task.audioDurScale) || 100)
                : (Number(task.audioDurScale) || 100);
            const _bgDurFactor = baseBgDurScale / 100;
            const _audioDurFactor = baseAudioDurScale / 100;
            const _subDurFactor = voiceSource
                ? _audioDurFactor
                : (_audioDurFactor !== 1.0 ? _audioDurFactor : _bgDurFactor);

            const rawSubDuration = Array.isArray(task.segments) && task.segments.length > 0
                ? Math.max(0, ...task.segments.map(seg => parseFloat(seg?.end) || 0))
                : 0;
            const effectiveSubDuration = rawSubDuration * _subDurFactor;

            let maxFlipperDuration = 0;
            if (Array.isArray(task.overlays)) {
                for (const ov of task.overlays) {
                    if (ov && !ov.disabled && ov.flipper_enabled) {
                        const text = (ov.type === 'textcard') ? (ov.body_text || '') : (ov.content || '');
                        const lines = String(text).split('\n').map(l => l.trim()).filter(l => l.length > 0);
                        const flipperLines = parseInt(ov.flipper_lines, 10) || 2;
                        const flipperDurPerChunk = parseFloat(ov.flipper_duration) || 2.0;
                        const totalChunks = Math.ceil(lines.length / flipperLines);
                        const flipperDur = (parseFloat(ov.start) || 0) + (totalChunks * flipperDurPerChunk);
                        if (flipperDur > maxFlipperDuration) maxFlipperDuration = flipperDur;
                    }
                }
            }

            const resolvedCustomDur = typeof resolveReelsCustomDuration === 'function'
                ? resolveReelsCustomDuration(task, globalCustomDuration)
                : 0;
            let expectedMainDur = 0;

            if (maxFlipperDuration > 0) {
                expectedMainDur = maxFlipperDuration;
            } else if (resolvedCustomDur > 0) {
                expectedMainDur = resolvedCustomDur;
            } else {
                if (voiceSource) {
                    const rawAudioDur = await _getOrProbeReelsMediaDuration(voiceSource);
                    if (rawAudioDur > 0) {
                        expectedMainDur = Math.max(rawAudioDur * _audioDurFactor, effectiveSubDuration);
                    }
                }
                if ((!expectedMainDur || expectedMainDur <= 0) && task.contentVideoPath) {
                    const rawCvDur = await _getOrProbeReelsMediaDuration(task.contentVideoPath);
                    if (rawCvDur > 0) {
                        const trimS = parseFloat(task.contentVideoTrimStart) || 0;
                        const trimE = parseFloat(task.contentVideoTrimEnd) || 0;
                        const cvDur = (trimE > trimS && trimS >= 0) ? (trimE - trimS) : Math.max(0, rawCvDur - trimS);
                        if (cvDur > 0) {
                            expectedMainDur = Math.max(cvDur * _bgDurFactor, effectiveSubDuration);
                        }
                    }
                }
                if ((!expectedMainDur || expectedMainDur <= 0) && bgPath) {
                    const rawBgDur = await _getOrProbeReelsMediaDuration(bgPath);
                    if (rawBgDur > 0) {
                        expectedMainDur = Math.max(rawBgDur * _bgDurFactor, effectiveSubDuration);
                    }
                }
                if (!expectedMainDur || expectedMainDur <= 0) {
                    expectedMainDur = Math.max(effectiveSubDuration, Number(task.duration) || 5);
                }
            }

            const expectedTotalDur = prefixDur + expectedMainDur;
            // 未超过 2分58秒（178.0秒）：保持 1.0x 原始速度导出
            if (expectedTotalDur <= FLOWCUE_TRIGGER_SECONDS) {
                if (typeof onLog === 'function') {
                    onLog(`⏱️ [自动调速检查] 当前时长 ${expectedTotalDur.toFixed(2)}s ≤ 2分58秒(178s)，保持 1.00x 原始速度导出`);
                }
                return {
                    applied: false,
                    expectedTotalDur,
                    targetTotalDur: expectedTotalDur,
                    speedDurFactor: 1.0,
                };
            }

            // 超过 2分58秒（178.0秒）：自动加速，使最终视频时长低于且接近 2分58秒（目标 177.5s）
            const targetMainDur = Math.max(1.0, FLOWCUE_TARGET_SECONDS - prefixDur);
            const speedDurFactor = targetMainDur / expectedMainDur;
            const playbackSpeed = 1 / speedDurFactor;

            // 关键：同时设置 bgDurScale 与 audioDurScale 为完全相同的精确缩放百分比，
            // 确保背景视频、前景口播视频、人声音轨、核对的 SRT 字幕（含逐词时间戳 words）100% 同步缩放！
            const nextBgScale = Number((baseBgDurScale * speedDurFactor).toFixed(4));
            const nextAudioScale = Number((baseAudioDurScale * speedDurFactor).toFixed(4));
            task.bgDurScale = nextBgScale;
            task.audioDurScale = nextAudioScale;

            // 若 contentVideoPath 与人声源是同一视频文件，避免 FFmpeg 重复混音
            if (task.contentVideoPath && voiceSource && task.contentVideoPath === voiceSource) {
                task.contentVideoVolume = 0;
            }

            if (resolvedCustomDur > 0) {
                task.customDuration = Number((resolvedCustomDur * speedDurFactor).toFixed(3));
            }

            // 同步缩放覆层时间轴与翻转器
            if (Array.isArray(task.overlays)) {
                task.overlays.forEach(ov => {
                    if (!ov || typeof ov !== 'object') return;
                    const startVal = parseFloat(ov.start);
                    if (Number.isFinite(startVal) && startVal > 0) {
                        ov.start = Number((startVal * speedDurFactor).toFixed(3));
                    }
                    const endVal = parseFloat(ov.end);
                    if (Number.isFinite(endVal) && endVal > 0 && endVal < 9000) {
                        ov.end = Number((endVal * speedDurFactor).toFixed(3));
                    }
                    if (ov.flipper_enabled) {
                        const fDur = parseFloat(ov.flipper_duration);
                        if (Number.isFinite(fDur) && fDur > 0) {
                            ov.flipper_duration = Number((fDur * speedDurFactor).toFixed(4));
                        }
                    }
                    if (Array.isArray(ov.subtitle_time_slices)) {
                        ov.subtitle_time_slices.forEach(slice => {
                            if (!slice || typeof slice !== 'object') return;
                            if (Number.isFinite(Number(slice.startSec))) {
                                slice.startSec = Number((Number(slice.startSec) * speedDurFactor).toFixed(3));
                            }
                            if (slice.endSec != null && Number.isFinite(Number(slice.endSec))) {
                                slice.endSec = Number((Number(slice.endSec) * speedDurFactor).toFixed(3));
                            }
                        });
                    }
                });
            }

            if (Array.isArray(task.subtitleTimeSlices)) {
                task.subtitleTimeSlices.forEach(slice => {
                    if (!slice || typeof slice !== 'object') return;
                    if (Number.isFinite(Number(slice.startSec))) {
                        slice.startSec = Number((Number(slice.startSec) * speedDurFactor).toFixed(3));
                    }
                    if (slice.endSec != null && Number.isFinite(Number(slice.endSec))) {
                        slice.endSec = Number((Number(slice.endSec) * speedDurFactor).toFixed(3));
                    }
                });
            }

            // 同步缩放插入素材片段（insertClips 与 insertAudio）
            if (Array.isArray(task.insertClips)) {
                task.insertClips.forEach(item => {
                    if (!item || typeof item !== 'object') return;
                    if (Number.isFinite(Number(item.timelineStart))) {
                        item.timelineStart = Number((Number(item.timelineStart) * speedDurFactor).toFixed(3));
                    }
                    if (Number.isFinite(Number(item.duration))) {
                        item.duration = Number((Number(item.duration) * speedDurFactor).toFixed(3));
                    }
                });
            }
            if (Array.isArray(task.insertAudio)) {
                task.insertAudio.forEach(item => {
                    if (!item || typeof item !== 'object') return;
                    if (Number.isFinite(Number(item.timelineStart))) {
                        item.timelineStart = Number((Number(item.timelineStart) * speedDurFactor).toFixed(3));
                    }
                    if (Number.isFinite(Number(item.duration))) {
                        item.duration = Number((Number(item.duration) * speedDurFactor).toFixed(3));
                    }
                });
            }

            const finalTargetTotal = prefixDur + targetMainDur;
            if (typeof onLog === 'function') {
                onLog(
                    `⏱️ [自动调速 ≤2分58秒] 原时长 ${expectedTotalDur.toFixed(2)}s 已超过 2分58秒(178s)，` +
                    `已自动加速 ${playbackSpeed.toFixed(3)}x（时长缩放 ${(speedDurFactor * 100).toFixed(2)}%），` +
                    `目标成片 ${finalTargetTotal.toFixed(2)}s (≤2分58秒)，视频、音频与核对的 SRT 字幕已 100% 同步加速！`
                );
            }

            return {
                applied: true,
                expectedTotalDur,
                targetTotalDur: finalTargetTotal,
                speedDurFactor,
                playbackSpeed,
                bgDurScale: task.bgDurScale,
                audioDurScale: task.audioDurScale,
            };
        };

        window._applyUnder3MinSpeedScalingToTask = flowcueApplyUnder3Min;
        try {
            _applyUnder3MinSpeedScalingToTask = flowcueApplyUnder3Min;
        } catch (_) {}

        // 当用户手动调节背景视频速度（#reels-bg-dur-scale-num）且任务无独立音频轨时，同步 audioDurScale 以保证预览与导出字幕不串行
        if (typeof window.reelsSaveBgConfigUI === 'function' && !window.reelsSaveBgConfigUI._flowcueWrapped) {
            const origSaveBg = window.reelsSaveBgConfigUI;
            const wrappedSaveBg = function (...args) {
                const res = origSaveBg.apply(this, args);
                try {
                    const t = typeof _getSelectedTask === 'function' ? _getSelectedTask() : null;
                    if (t && !t.audioPath && t.bgDurScale) {
                        t.audioDurScale = t.bgDurScale;
                    }
                } catch (_) {}
                return res;
            };
            wrappedSaveBg._flowcueWrapped = true;
            window.reelsSaveBgConfigUI = wrappedSaveBg;
        }

        // 在导出 isolatedWysiwygExport / reelsWysiwygExport 时，如果视频被变速，同步在导出视频旁输出变速后的同名 .srt 字幕文件
        if (window.electronAPI && typeof window.electronAPI.isolatedWysiwygExport === 'function' && !window.electronAPI.isolatedWysiwygExport._flowcueWrapped) {
            const origIsolated = window.electronAPI.isolatedWysiwygExport.bind(window.electronAPI);
            const wrappedIsolated = async function (opts = {}) {
                const res = await origIsolated(opts);
                try {
                    const p = opts.params || {};
                    const outMp4 = p.outputPath || '';
                    const segs = Array.isArray(p.segments) ? p.segments : [];
                    const aFactor = (Number(p.audioDurScale) || 100) / 100;
                    const bFactor = (Number(p.bgDurScale) || 100) / 100;
                    const factor = p.voicePath ? aFactor : (aFactor !== 1.0 ? aFactor : bFactor);
                    if (outMp4 && segs.length > 0 && Math.abs(factor - 1.0) > 0.0001 && window.require) {
                        const fs = window.require('fs');
                        const outSrt = outMp4.replace(/\.[^.]+$/, '.srt');
                        const lines = segs.map((seg, i) => {
                            const sMs = (Number(seg.start) || 0) * factor * 1000;
                            const eMs = (Number(seg.end) || 0) * factor * 1000;
                            const txt = String(seg.edited_text || seg.text || '').trim();
                            return `${i + 1}\n${formatSrtTimeMs(sMs)} --> ${formatSrtTimeMs(eMs)}\n${txt}\n`;
                        });
                        fs.writeFileSync(outSrt, lines.join('\n'), 'utf-8');
                    }
                } catch (err) {
                    console.warn('[FlowCue] 导出同步变速 SRT 副本失败:', err);
                }
                return res;
            };
            wrappedIsolated._flowcueWrapped = true;
            window.electronAPI.isolatedWysiwygExport = wrappedIsolated;
        }

        return true;
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 4. 批量表格（Batch Table）直接选择 & 复制/粘贴预设名称批量设置字幕预设和覆层预设
    // ═══════════════════════════════════════════════════════════════════════
    function getAllSubtitlePresetNames() {
        const names = new Set();
        try {
            // 1. 优先读取批量Reels「T 字幕 → 全样式预设」真实引擎（reels_subtitle_presets + 内置预设）
            if (window.ReelsStyleEngine && typeof window.ReelsStyleEngine.loadSubtitlePresets === 'function') {
                const data = window.ReelsStyleEngine.loadSubtitlePresets();
                const presetsObj = data && data.presets && typeof data.presets === 'object' ? data.presets : {};
                Object.keys(presetsObj).forEach(k => {
                    const clean = String(k || '').trim();
                    if (clean) names.add(clean);
                });
            }
        } catch (_) {}
        try {
            // 2. 直接读取 localStorage 中的 reels_subtitle_presets（兜底）
            const raw = JSON.parse(localStorage.getItem('reels_subtitle_presets') || '{}');
            const presetsObj = raw && raw.presets && typeof raw.presets === 'object' ? raw.presets : {};
            Object.keys(presetsObj).forEach(k => {
                const clean = String(k || '').trim();
                if (clean) names.add(clean);
            });
        } catch (_) {}
        try {
            // 3. 兼容内置预设与旧版 reels_style_presets 键
            if (window.REELS_BUILTIN_PRESETS) {
                Object.keys(window.REELS_BUILTIN_PRESETS).forEach(k => {
                    const clean = String(k || '').trim();
                    if (clean) names.add(clean);
                });
            }
            const custom = JSON.parse(localStorage.getItem('reels_style_presets') || '{}');
            if (custom && typeof custom === 'object') {
                Object.keys(custom).forEach(k => {
                    const clean = String(k || '').trim();
                    if (clean) names.add(clean);
                });
            }
        } catch (_) {}
        return Array.from(names);
    }

    function getAllOverlayPresetNames() {
        const names = new Set();
        try {
            if (window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS) {
                Object.keys(window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS).forEach(k => names.add(k));
            }
            const custom = JSON.parse(localStorage.getItem('reels_overlay_group_presets') || '{}');
            Object.keys(custom).forEach(k => names.add(k));
        } catch (_) {}
        return Array.from(names);
    }

    function matchPresetNameFuzzy(rawInput, candidates) {
        const clean = String(rawInput || '').trim();
        if (!clean || clean === '默认' || clean === '无' || clean === '无覆层' || clean === '无预设') return '';
        if (candidates.includes(clean)) return clean;
        const lower = clean.toLowerCase();
        const exactCaseInsensitive = candidates.find(c => c.toLowerCase() === lower);
        if (exactCaseInsensitive) return exactCaseInsensitive;
        const partial = candidates.find(c => c.toLowerCase().includes(lower) || lower.includes(c.toLowerCase()));
        return partial || clean;
    }

    function resolveSubtitlePresetStyleObject(presetName) {
        const name = String(presetName || '').trim();
        if (!name) return null;
        try {
            if (window.ReelsStyleEngine && typeof window.ReelsStyleEngine.loadSubtitlePresets === 'function') {
                const data = window.ReelsStyleEngine.loadSubtitlePresets();
                if (data && data.presets && Object.prototype.hasOwnProperty.call(data.presets, name)) {
                    if (typeof window.ReelsStyleEngine.applySubtitlePreset === 'function') {
                        return cloneJsonSafe(window.ReelsStyleEngine.applySubtitlePreset(name));
                    }
                    return cloneJsonSafe(data.presets[name]);
                }
            }
        } catch (_) {}
        try {
            const raw = JSON.parse(localStorage.getItem('reels_subtitle_presets') || '{}');
            if (raw && raw.presets && Object.prototype.hasOwnProperty.call(raw.presets, name)) {
                return cloneJsonSafe(raw.presets[name]);
            }
        } catch (_) {}
        return null;
    }

    function syncSelectedTaskSubtitlePresetUI(task) {
        if (!task) return;
        const presetName = String(task._subtitlePreset || '').trim();
        try {
            const hiddenInput = document.getElementById('reels-preset-select');
            if (hiddenInput) hiddenInput.value = presetName;
            const span = document.querySelector('#reels-preset-select-trigger span');
            if (span) span.textContent = presetName || '-- 改全部样式 --';
        } catch (_) {}
        try {
            const styleObj = (typeof _resolveSubtitleStyleForTask === 'function' ? _resolveSubtitleStyleForTask(task) : null)
                || (typeof window._resolveSubtitleStyleForTask === 'function' ? window._resolveSubtitleStyleForTask(task) : null)
                || resolveSubtitlePresetStyleObject(presetName)
                || task.subtitleStyle;
            if (styleObj && typeof styleObj === 'object') {
                if (window._reelsState) {
                    window._reelsState.style = Object.assign({}, window._reelsState.style || {}, styleObj);
                }
                if (typeof _writeStyleToUI === 'function') {
                    _writeStyleToUI(styleObj);
                } else if (typeof window._writeStyleToUI === 'function') {
                    window._writeStyleToUI(styleObj);
                }
            }
        } catch (_) {}
    }

    function applySubtitlePresetToTaskRow(idx, presetNameRaw) {
        const tasks = window._reelsState?.tasks || [];
        const task = tasks[idx];
        if (!task) return false;
        const candidates = getAllSubtitlePresetNames();
        const matched = matchPresetNameFuzzy(presetNameRaw, candidates);
        task._subtitlePreset = matched;
        if (matched) {
            const styleObj = resolveSubtitlePresetStyleObject(matched);
            if (styleObj && typeof styleObj === 'object') {
                task.subtitleStyle = cloneJsonSafe(styleObj) || styleObj;
            }
        }
        if (window._reelsState && window._reelsState.selectedIdx === idx) {
            syncSelectedTaskSubtitlePresetUI(task);
        }
        return true;
    }

    function applyOverlayPresetToTaskRow(idx, presetNameRaw) {
        const tasks = window._reelsState?.tasks || [];
        const task = tasks[idx];
        if (!task) return false;
        const candidates = getAllOverlayPresetNames();
        const matched = matchPresetNameFuzzy(presetNameRaw, candidates);
        // 同步更新当前 DOM 中的 .rbt-card-tpl-select，防止 _renderBatchTable 内部的 _applyBatchTableChanges 用旧空值覆盖
        const domSelect = document.querySelector(`.rbt-card-tpl-select[data-idx="${idx}"]`);
        if (!matched) {
            task._overlayPresetName = '';
            task.overlays = [];
            if (domSelect) domSelect.value = '';
            return true;
        }
        task._overlayPresetName = matched;
        if (domSelect) {
            if (!Array.from(domSelect.options).some(opt => opt.value === matched)) {
                const opt = document.createElement('option');
                opt.value = matched;
                opt.textContent = matched;
                domSelect.appendChild(opt);
            }
            domSelect.value = matched;
        }
        if (typeof _applyAndVerifyOverlayGroupPresetToTask === 'function') {
            _applyAndVerifyOverlayGroupPresetToTask(task, matched, { addScroll: false, clearText: false });
        } else if (typeof _applyOverlayGroupPresetToTask === 'function') {
            _applyOverlayGroupPresetToTask(task, matched, { addScroll: false, clearText: false });
        }
        if (typeof _syncSelectedTaskOverlayMgrIfNeeded === 'function') {
            _syncSelectedTaskOverlayMgrIfNeeded(idx);
        }
        return true;
    }

    function getTargetRowIndicesForBatchPaste(anchorIdx) {
        let selected = [];
        try {
            if (typeof _getSelectedIndices === 'function') {
                selected = _getSelectedIndices();
            } else if (window._batchTableState?.selectedRows) {
                selected = Array.from(window._batchTableState.selectedRows);
            }
        } catch (_) {}
        if (selected.length > 1 && (anchorIdx == null || selected.includes(anchorIdx))) {
            return selected.slice().sort((a, b) => a - b);
        }
        if (anchorIdx != null && anchorIdx >= 0) {
            return [anchorIdx];
        }
        const total = window._reelsState?.tasks?.length || 0;
        if (selected.length === 1) return selected;
        return Array.from({ length: total }, (_, i) => i);
    }

    function handleBatchPresetPaste(kind, rawText, anchorIdx = null) {
        const lines = String(rawText ?? '')
            .split(/\r?\n/)
            .map(s => s.trim())
            .filter(Boolean);
        if (lines.length === 0) return;

        const tasks = window._reelsState?.tasks || [];
        if (tasks.length === 0) return;

        let appliedCount = 0;
        if (lines.length === 1) {
            // 单行预设名称：
            // - 若点击的是列标题 📋粘贴按钮 (anchorIdx == null)，且未勾选特定行，则一键填充整列所有任务！
            // - 若勾选了多行，则一键填充所有勾选行！
            const indices = getTargetRowIndicesForBatchPaste(anchorIdx);
            const presetName = lines[0];
            indices.forEach(idx => {
                if (kind === 'subtitle') {
                    if (applySubtitlePresetToTaskRow(idx, presetName)) appliedCount++;
                } else {
                    if (applyOverlayPresetToTaskRow(idx, presetName)) appliedCount++;
                }
            });
        } else {
            // 多行预设名称（如从 Excel / Google Sheets 整列复制多行预设名）：
            // 从 anchorIdx（或第 0 行 / 勾选行）开始按行依次填入整列！
            const selected = (typeof _getSelectedIndices === 'function') ? _getSelectedIndices() : [];
            if (anchorIdx == null && selected.length === lines.length) {
                selected.forEach((rowIdx, i) => {
                    if (kind === 'subtitle') {
                        if (applySubtitlePresetToTaskRow(rowIdx, lines[i])) appliedCount++;
                    } else {
                        if (applyOverlayPresetToTaskRow(rowIdx, lines[i])) appliedCount++;
                    }
                });
            } else {
                const startRow = anchorIdx != null && anchorIdx >= 0 ? anchorIdx : (selected.length > 0 && selected.length < tasks.length ? selected[0] : 0);
                for (let i = 0; i < lines.length; i++) {
                    const rowIdx = startRow + i;
                    if (rowIdx >= tasks.length) break;
                    if (kind === 'subtitle') {
                        if (applySubtitlePresetToTaskRow(rowIdx, lines[i])) appliedCount++;
                    } else {
                        if (applyOverlayPresetToTaskRow(rowIdx, lines[i])) appliedCount++;
                    }
                }
            }
        }

        if (typeof _renderBatchTable === 'function') _renderBatchTable();
        if (typeof reelsUpdatePreview === 'function') reelsUpdatePreview();
        if (typeof window.reelsSaveHistory === 'function') window.reelsSaveHistory();
        if (typeof showToast === 'function') {
            const label = kind === 'subtitle' ? '动态字幕模版' : '覆层预设';
            showToast(`✅ 已按预设名称批量设置 ${appliedCount} 行的【${label}】`, 'success', 2800);
        }
    }

    function handleBatchPresetPasteOnInput(inputEl, pastedText) {
        if (!inputEl) return;
        const kind = inputEl.dataset.presetKind || 'subtitle';
        const idx = parseInt(inputEl.dataset.idx, 10);
        handleBatchPresetPaste(kind, pastedText, Number.isFinite(idx) ? idx : null);
    }

    function populateDatalistSafely(listEl, names) {
        const list = Array.isArray(names) ? names.map((n) => String(n)) : [];
        const sig = JSON.stringify(list);
        if (listEl.dataset.lastSig === sig) return;
        listEl.dataset.lastSig = sig;
        listEl.replaceChildren();
        const frag = document.createDocumentFragment();
        for (const name of list) {
            const opt = document.createElement('option');
            opt.value = name;
            frag.appendChild(opt);
        }
        listEl.appendChild(frag);
    }

    function ensurePresetDatalists() {
        let subList = document.getElementById('flowcue-sub-presets-datalist');
        if (!subList) {
            subList = document.createElement('datalist');
            subList.id = 'flowcue-sub-presets-datalist';
            document.body.appendChild(subList);
        }
        populateDatalistSafely(subList, getAllSubtitlePresetNames());

        let ovList = document.getElementById('flowcue-ov-presets-datalist');
        if (!ovList) {
            ovList = document.createElement('datalist');
            ovList.id = 'flowcue-ov-presets-datalist';
            document.body.appendChild(ovList);
        }
        populateDatalistSafely(ovList, getAllOverlayPresetNames());
    }

    function getBatchTableContainerEl() {
        return (
            document.getElementById('reels-batch-table-container') ||
            document.getElementById('reels-batch-table-overlay') ||
            (document.getElementById('rbt-table') ? document.getElementById('rbt-table').closest('div') : null)
        );
    }

    function enhanceBatchTablePresetColumns() {
        const container = getBatchTableContainerEl();
        if (!container) return;

        ensurePresetDatalists();
        updateUnder3MinCheckboxUI();

        // 1. 增强表头「动态字幕模版」和「覆层预设」：使用与其他列完全一致的 .rbt-th-wrap 布局，加入「📋」整列粘贴和「清」按钮
        const ths = container.querySelectorAll('thead th.rbt-col-tpl');
        ths.forEach((th, colIdx) => {
            if (th.dataset.flowcueEnhanced === '1') return;
            const text = (th.textContent || '').trim();
            const isSub = text.includes('字幕') || colIdx === 0;
            const kind = isSub ? 'subtitle' : 'overlay';
            const titleLabel = isSub ? '动态字幕模版' : '覆层预设';
            th.dataset.flowcueEnhanced = '1';
            th.style.minWidth = isSub ? '186px' : '168px';
            th.innerHTML = `
                <div class="rbt-th-wrap">
                    <span>${titleLabel}</span>
                    ${isSub ? '<button type="button" class="rbt-th-paste flowcue-col-sub-random" title="打开字幕样式组合，平均随机分配到已勾选任务" style="opacity:1 !important;pointer-events:auto !important;">🎲</button>' : ''}
                    <button type="button" class="rbt-th-paste flowcue-col-preset-paste" data-kind="${kind}" title="从剪贴板粘贴整列【${titleLabel}】名称（支持从Excel粘贴多行或单个预设名填充整列）" style="opacity:1 !important;pointer-events:auto !important;">📋</button>
                    <button type="button" class="rbt-th-clear flowcue-col-preset-clear" data-kind="${kind}" title="清空该列【${titleLabel}】" style="opacity:1 !important;pointer-events:auto !important;">清</button>
                </div>
            `;
            const randomBtn = th.querySelector('.flowcue-col-sub-random');
            randomBtn?.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
                openRandomSubtitleAssignModal();
            }, true);
            const pasteBtn = th.querySelector('.flowcue-col-preset-paste');
            const clearBtn = th.querySelector('.flowcue-col-preset-clear');
            pasteBtn?.addEventListener('click', async (e) => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
                const clipText = await readClipboardTextSyncOrAsync();
                if (!clipText || !clipText.trim()) {
                    if (typeof showToast === 'function') {
                        showToast(`剪贴板为空！请先复制${titleLabel}名称再点击 📋 粘贴整列`, 'warning', 2500);
                    }
                    return;
                }
                handleBatchPresetPaste(kind, clipText, null);
            }, true);
            clearBtn?.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
                const indices = getTargetRowIndicesForBatchPaste(null);
                indices.forEach(idx => {
                    if (kind === 'subtitle') applySubtitlePresetToTaskRow(idx, '');
                    else applyOverlayPresetToTaskRow(idx, '');
                });
                if (typeof _renderBatchTable === 'function') _renderBatchTable();
                if (typeof reelsUpdatePreview === 'function') reelsUpdatePreview();
                if (typeof showToast === 'function') {
                    showToast(`✅ 已清空 ${indices.length} 行的【${titleLabel}】`, 'success', 2200);
                }
            }, true);
        });

        // 2. 增强每一行的「动态字幕模版」与「覆层预设」单元格：
        //    同时提供可粘贴整列/单行预设名称的输入框 + 原有下拉选择器 + 📋复制按钮
        const rows = container.querySelectorAll('tbody tr.rbt-row');
        rows.forEach((tr) => {
            const idx = parseInt(tr.dataset.idx, 10);
            if (Number.isNaN(idx)) return;
            const task = window._reelsState?.tasks?.[idx];
            if (!task) return;

            // (A) 动态字幕模版单元格
            const subTrigger = tr.querySelector('.rbt-sub-tpl-trigger');
            if (subTrigger) {
                const td = subTrigger.closest('td');
                if (td && !subTrigger.dataset.flowcueSubEnhanced && !td.dataset.flowcueSubCell && !td.querySelector('.flowcue-tpl-name-input')) {
                    subTrigger.dataset.flowcueSubEnhanced = '1';
                    td.dataset.flowcueSubCell = '1';
                    td.style.minWidth = '168px';
                    const curSub = task._subtitlePreset || '';

                    const wrapper = document.createElement('div');
                    wrapper.className = 'flowcue-sub-cell-wrap';
                    wrapper.style.cssText = 'display:flex;align-items:center;gap:3px;width:100%;';

                    subTrigger.style.cssText = 'cursor:pointer;font-size:10px;padding:0 5px;height:22px;display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;background:rgba(99,102,241,0.22);border:1px solid rgba(99,102,241,0.45);border-radius:3px;color:#c7d2fe;';
                    subTrigger.innerHTML = '<span>▼</span>';
                    subTrigger.title = '点击打开字幕模版下拉选择器';

                    const nameInput = document.createElement('input');
                    nameInput.type = 'text';
                    nameInput.className = 'flowcue-tpl-name-input';
                    nameInput.setAttribute('list', 'flowcue-sub-presets-datalist');
                    nameInput.dataset.idx = String(idx);
                    nameInput.dataset.presetKind = 'subtitle';
                    nameInput.value = curSub;
                    nameInput.placeholder = '默认 (可粘贴整列)';
                    nameInput.title = '可直接输入或按 Ctrl+V 粘贴字幕预设名称（支持直接粘贴多行整列，或配合表头 📋 按钮粘贴整列）';
                    nameInput.style.cssText = 'flex:1;min-width:72px;height:22px;font-size:11px;padding:0 5px;background:rgba(0,0,0,0.38);color:#fff;border:1px solid rgba(255,255,255,0.16);border-radius:3px;box-sizing:border-box;';

                    const copyBtn = document.createElement('button');
                    copyBtn.type = 'button';
                    copyBtn.className = 'rbt-btn-tiny';
                    copyBtn.textContent = '📋';
                    copyBtn.title = '复制此行的字幕模版名称';
                    copyBtn.style.cssText = 'padding:0 4px;height:22px;font-size:10px;flex-shrink:0;cursor:pointer;';

                    copyBtn.addEventListener('click', async (ev) => {
                        ev.stopPropagation();
                        const valToCopy = nameInput.value || task._subtitlePreset || '';
                        if (!valToCopy) {
                            if (typeof showToast === 'function') showToast('当前行使用的是默认字幕模版', 'warning', 1800);
                            return;
                        }
                        await writeClipboardTextSyncOrAsync(valToCopy);
                        if (typeof showToast === 'function') showToast(`📋 已复制字幕模版名: ${valToCopy}`, 'info', 2000);
                    });

                    nameInput.addEventListener('paste', (ev) => {
                        ev.preventDefault();
                        ev.stopPropagation();
                        ev.stopImmediatePropagation();
                        const txt = (ev.clipboardData || window.clipboardData)?.getData('text') || '';
                        if (txt) handleBatchPresetPaste('subtitle', txt, idx);
                    }, true);

                    nameInput.addEventListener('keydown', (ev) => {
                        if (ev.key === 'Enter') {
                            ev.preventDefault();
                            handleBatchPresetPaste('subtitle', nameInput.value, idx);
                        }
                    });

                    nameInput.addEventListener('change', () => {
                        applySubtitlePresetToTaskRow(idx, nameInput.value);
                        if (typeof _renderBatchTable === 'function') _renderBatchTable();
                        if (typeof reelsUpdatePreview === 'function') reelsUpdatePreview();
                    });

                    td.insertBefore(wrapper, subTrigger);
                    wrapper.appendChild(nameInput);
                    wrapper.appendChild(subTrigger);
                    wrapper.appendChild(copyBtn);
                } else if (td) {
                    const existingInput = td.querySelector('.flowcue-tpl-name-input');
                    if (existingInput && document.activeElement !== existingInput) {
                        const targetVal = task._subtitlePreset || '';
                        if (existingInput.value !== targetVal) {
                            existingInput.value = targetVal;
                        }
                    }
                }
            }

            // (B) 覆层预设单元格
            const cardSelect = tr.querySelector('.rbt-card-tpl-select');
            if (cardSelect) {
                const td = cardSelect.closest('td');
                if (td && !cardSelect.dataset.flowcueOvEnhanced && !td.dataset.flowcueOvCell && !td.querySelector('.flowcue-tpl-name-input')) {
                    cardSelect.dataset.flowcueOvEnhanced = '1';
                    td.dataset.flowcueOvCell = '1';
                    td.style.minWidth = '168px';
                    const curOv = task._overlayPresetName || '';

                    const wrapper = document.createElement('div');
                    wrapper.className = 'flowcue-ov-cell-wrap';
                    wrapper.style.cssText = 'display:flex;align-items:center;gap:3px;width:100%;';

                    cardSelect.style.cssText = 'width:52px;height:22px;font-size:10px;padding:0 2px;flex-shrink:0;';
                    cardSelect.title = '下拉选择覆层预设';

                    const nameInput = document.createElement('input');
                    nameInput.type = 'text';
                    nameInput.className = 'flowcue-tpl-name-input';
                    nameInput.setAttribute('list', 'flowcue-ov-presets-datalist');
                    nameInput.dataset.idx = String(idx);
                    nameInput.dataset.presetKind = 'overlay';
                    nameInput.value = curOv;
                    nameInput.placeholder = '无预设 (可粘贴整列)';
                    nameInput.title = '可直接输入或按 Ctrl+V 粘贴覆层预设名称（支持直接粘贴多行整列，或配合表头 📋 按钮粘贴整列）';
                    nameInput.style.cssText = 'flex:1;min-width:72px;height:22px;font-size:11px;padding:0 5px;background:rgba(0,0,0,0.38);color:#fff;border:1px solid rgba(255,255,255,0.16);border-radius:3px;box-sizing:border-box;';

                    const copyBtn = document.createElement('button');
                    copyBtn.type = 'button';
                    copyBtn.className = 'rbt-btn-tiny';
                    copyBtn.textContent = '📋';
                    copyBtn.title = '复制此行的覆层预设名称';
                    copyBtn.style.cssText = 'padding:0 4px;height:22px;font-size:10px;flex-shrink:0;cursor:pointer;';

                    copyBtn.addEventListener('click', async (ev) => {
                        ev.stopPropagation();
                        const valToCopy = nameInput.value || task._overlayPresetName || '';
                        if (!valToCopy) {
                            if (typeof showToast === 'function') showToast('当前行未设置覆层预设名称', 'warning', 1800);
                            return;
                        }
                        await writeClipboardTextSyncOrAsync(valToCopy);
                        if (typeof showToast === 'function') showToast(`📋 已复制覆层预设名: ${valToCopy}`, 'info', 2000);
                    });

                    nameInput.addEventListener('paste', (ev) => {
                        ev.preventDefault();
                        ev.stopPropagation();
                        ev.stopImmediatePropagation();
                        const txt = (ev.clipboardData || window.clipboardData)?.getData('text') || '';
                        if (txt) handleBatchPresetPaste('overlay', txt, idx);
                    }, true);

                    nameInput.addEventListener('keydown', (ev) => {
                        if (ev.key === 'Enter') {
                            ev.preventDefault();
                            handleBatchPresetPaste('overlay', nameInput.value, idx);
                        }
                    });

                    nameInput.addEventListener('change', () => {
                        applyOverlayPresetToTaskRow(idx, nameInput.value);
                        if (typeof _renderBatchTable === 'function') _renderBatchTable();
                        if (typeof reelsUpdatePreview === 'function') reelsUpdatePreview();
                    });

                    cardSelect.addEventListener('change', () => {
                        setTimeout(() => {
                            if (document.activeElement !== nameInput) {
                                nameInput.value = cardSelect.value || task._overlayPresetName || '';
                            }
                        }, 30);
                    });

                    td.insertBefore(wrapper, cardSelect);
                    wrapper.appendChild(nameInput);
                    wrapper.appendChild(cardSelect);
                    wrapper.appendChild(copyBtn);
                } else if (td) {
                    const existingInput = td.querySelector('.flowcue-tpl-name-input');
                    if (existingInput && document.activeElement !== existingInput) {
                        const targetVal = task._overlayPresetName || cardSelect.value || '';
                        if (existingInput.value !== targetVal) {
                            existingInput.value = targetVal;
                        }
                    }
                }
            }
        });
    }

    function syncSavedAlignLanguageUI() {
        try {
            const savedLang = (localStorage.getItem('reels_align_language') || '').trim();
            const rbtLangInput = document.getElementById('rbt-align-lang');
            const rbtLangBtn = document.getElementById('rbt-lang-picker-btn');
            const rbtLangList = document.getElementById('rbt-lang-list');
            const mainLangSelect = document.getElementById('reels-align-lang');

            // 确保批量Reels语言列表和下拉框包含罗马尼亚语 (ro)、希腊语 (el)、乌克兰语 (uk) 和俄语 (ru)
            const extraLangs = [
                { code: 'ro', label: '罗马尼亚语 (ro)', shortLabel: '罗马尼亚语 (Romanian)' },
                { code: 'el', label: '希腊语 (el)', shortLabel: '希腊语 (Greek)' },
                { code: 'uk', label: '乌克兰语 (uk)', shortLabel: '乌克兰语 (Ukrainian)' },
                { code: 'ru', label: '俄语 (ru)', shortLabel: '俄语 (Russian)' },
            ];
            if (rbtLangList) {
                extraLangs.forEach(({ code, label }) => {
                    if (!rbtLangList.querySelector(`[data-lang="${code}"]`)) {
                        const item = document.createElement('div');
                        item.className = 'rbt-lang-item';
                        item.setAttribute('data-lang', code);
                        item.style.cssText = 'padding:5px 10px;cursor:pointer;font-size:12px;color:#eee;';
                        item.textContent = label;
                        item.addEventListener('click', () => {
                            if (rbtLangInput) rbtLangInput.value = code;
                            if (rbtLangBtn) rbtLangBtn.textContent = `${label} ▾`;
                            rbtLangList.style.display = 'none';
                            localStorage.setItem('reels_align_language', code);
                            schedulePresetBackupToDisk(60);
                        });
                        rbtLangList.appendChild(item);
                    }
                });
            }
            if (mainLangSelect) {
                extraLangs.forEach(({ code, shortLabel }) => {
                    if (!Array.from(mainLangSelect.options || []).some(o => o.value === code)) {
                        const opt = document.createElement('option');
                        opt.value = code;
                        opt.textContent = shortLabel;
                        mainLangSelect.appendChild(opt);
                    }
                });
            }

            if (savedLang) {
                if (rbtLangInput && rbtLangInput.value !== savedLang) {
                    rbtLangInput.value = savedLang;
                }
                if (rbtLangBtn) {
                    // 若下拉列表中有对应项则提取其显示文本，否则直接显示 savedLang + ' ▾'
                    let displayLabel = `${savedLang} ▾`;
                    if (rbtLangList) {
                        const matchedItem = rbtLangList.querySelector(`[data-lang="${CSS.escape(savedLang)}"]`);
                        if (matchedItem) {
                            const txt = (matchedItem.textContent || '').trim();
                            if (txt) displayLabel = `${txt} ▾`;
                        }
                    }
                    if (rbtLangBtn.textContent !== displayLabel) {
                        rbtLangBtn.textContent = displayLabel;
                    }
                }
                if (mainLangSelect && mainLangSelect.value !== savedLang) {
                    const hasOpt = Array.from(mainLangSelect.options || []).some(o => o.value === savedLang);
                    if (hasOpt) {
                        mainLangSelect.value = savedLang;
                    }
                }
            }

            if (rbtLangList && rbtLangList.dataset.flowcueLangPersistBound !== '1') {
                rbtLangList.dataset.flowcueLangPersistBound = '1';
                rbtLangList.addEventListener('click', () => {
                    setTimeout(() => {
                        const cur = (document.getElementById('rbt-align-lang')?.value || '').trim();
                        if (cur) {
                            localStorage.setItem('reels_align_language', cur);
                            schedulePresetBackupToDisk(60);
                        }
                    }, 20);
                });
            }

            if (mainLangSelect && mainLangSelect.dataset.flowcueLangPersistBound !== '1') {
                mainLangSelect.dataset.flowcueLangPersistBound = '1';
                mainLangSelect.addEventListener('change', () => {
                    const cur = (mainLangSelect.value || '').trim();
                    if (cur) {
                        localStorage.setItem('reels_align_language', cur);
                        schedulePresetBackupToDisk(60);
                    }
                });
            }
        } catch (e) {
            console.warn('[FlowCue] syncSavedAlignLanguageUI error:', e);
        }
    }

    function hookBatchTableRender() {
        if (typeof window._renderBatchTable === 'function' && !window._renderBatchTable._flowcueWrapped) {
            const origRender = window._renderBatchTable;
            const wrappedRender = function (...args) {
                const res = origRender.apply(this, args);
                try {
                    enhanceBatchTablePresetColumns();
                    ensureRandomSubtitleAssignButtons();
                    ensureAllRangeSlidersHaveNumberInput(getBatchTableContainerEl() || document);
                    syncSavedAlignLanguageUI();
                    applyReelsSlimMode();
                    bindBatchTableAlignGuard();
                } catch (e) {
                    console.warn('[FlowCue] enhanceBatchTablePresetColumns error:', e);
                }
                return res;
            };
            wrappedRender._flowcueWrapped = true;
            window._renderBatchTable = wrappedRender;
            try { _renderBatchTable = wrappedRender; } catch (_) {}
            return true;
        }
        return false;
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 5. 字幕预设、覆层预设、对齐语言与批量任务队列实时双保险自动备份（防止重启或更新丢失）
    // ═══════════════════════════════════════════════════════════════════════
    const PRESET_STORAGE_KEYS = [
        'reels_subtitle_presets',
        'reels_default_subtitle_preset',
        'reels_style_presets',
        'reels_overlay_presets',
        'reels_overlay_group_presets',
        'reels_multi_export_presets',
        'reels_export_presets',
        'reels_batch_custom_presets',
        'reels_custom_fonts',
        'reels_align_language',
        'rbt_align_source',
        'rbt_align_txt_col',
        'rbt_align_auto_detect',
        'reels_naming_mode',
        'reels_batch_config_autosave',
        'reels_autosave',
        'flowcue_dismissed_archive_paths',
        'flowcue_reels_pref_subs',
        'flowcue_reels_pref_loop',
        'flowcue_reels_pref_overlays',
        'flowcue_subtitle_preset_combos',
        'flowcue_subtitle_preset_active_combo',
    ];

    let _backupTimer = null;
    function schedulePresetBackupToDisk(delayMs = 350) {
        if (_backupTimer) clearTimeout(_backupTimer);
        _backupTimer = setTimeout(() => {
            try {
                const snapshot = {};
                PRESET_STORAGE_KEYS.forEach((k) => {
                    const v = localStorage.getItem(k);
                    if (typeof v === 'string' && v.length > 0) {
                        snapshot[k] = v;
                    }
                });
                if (Object.keys(snapshot).length === 0) return;
                if (window.electronAPI?.savePresetsBackup) {
                    window.electronAPI.savePresetsBackup(snapshot).catch(() => {});
                }
                if (CTRL_PORT > 0) {
                    fetch(`http://127.0.0.1:${CTRL_PORT}/backup-presets`, {
                        method: 'POST',
                        headers: buildCtrlHeaders(),
                        body: JSON.stringify({ entries: snapshot }),
                    }).catch(() => {});
                }
            } catch (_) {}
        }, delayMs);
    }

    window.__flowcueBackupStorageNow = () => schedulePresetBackupToDisk(30);
    window.addEventListener('beforeunload', () => {
        try {
            const snapshot = {};
            PRESET_STORAGE_KEYS.forEach((k) => {
                const v = localStorage.getItem(k);
                if (typeof v === 'string' && v.length > 0) {
                    snapshot[k] = v;
                }
            });
            if (Object.keys(snapshot).length > 0 && CTRL_PORT > 0) {
                fetch(`http://127.0.0.1:${CTRL_PORT}/backup-presets`, {
                    method: 'POST',
                    headers: buildCtrlHeaders(),
                    body: JSON.stringify({ entries: snapshot }),
                    keepalive: true,
                }).catch(() => {});
            }
        } catch (_) {}
    });

    const origSetItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
        try {
            origSetItem.call(this, key, value);
        } catch (err) {
            // 当覆层预设因包含大量 base64 缩略图而超出 localStorage 5MB 配额时，自动剥离缩略图重试，绝不让保存/更新静默失败！
            if (String(key) === 'reels_overlay_group_presets' && typeof value === 'string') {
                try {
                    const parsed = JSON.parse(value);
                    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                        const slim = {};
                        for (const [k, v] of Object.entries(parsed)) {
                            if (v && typeof v === 'object' && !Array.isArray(v)) {
                                const copy = { ...v };
                                delete copy.thumbnail;
                                slim[k] = copy;
                            } else {
                                slim[k] = v;
                            }
                        }
                        origSetItem.call(this, key, JSON.stringify(slim));
                    }
                } catch (_) {
                    throw err;
                }
            } else {
                throw err;
            }
        }
        if (PRESET_STORAGE_KEYS.includes(String(key))) {
            schedulePresetBackupToDisk();
        }
    };

    // ═══════════════════════════════════════════════════════════════════════
    // 5B. 修复覆层预设点击「更新」后未保存或下次选择仍回退旧预设的问题
    // ═══════════════════════════════════════════════════════════════════════
    function syncUpdatedPresetToMatchingTasks(presetName, serializedLayers, activeTaskRef = null) {
        try {
            const tasks = window._reelsState?.tasks;
            if (!Array.isArray(tasks) || !Array.isArray(serializedLayers) || !presetName) return 0;
            let syncedCount = 0;
            tasks.forEach((task) => {
                if (!task || task === activeTaskRef) return;
                if (task._overlayPresetName !== presetName) return;
                const oldOverlays = Array.isArray(task.overlays) ? task.overlays : [];
                const oldTextByType = new Map();
                const usedOld = new Set();
                const extractText = (ov) => {
                    if (!ov || typeof ov !== 'object') return null;
                    const t = {};
                    let has = false;
                    ['title_text', 'body_text', 'footer_text', 'content', 'scroll_title'].forEach((k) => {
                        if (typeof ov[k] === 'string' && ov[k].length > 0) {
                            t[k] = ov[k];
                            has = true;
                        }
                    });
                    return has ? t : null;
                };
                oldOverlays.forEach((ov) => {
                    const d = extractText(ov);
                    if (!d) return;
                    const tp = ov.type || 'unknown';
                    if (!oldTextByType.has(tp)) oldTextByType.set(tp, []);
                    oldTextByType.get(tp).push({ ov, d });
                });
                const nextText = (tp) => {
                    const list = oldTextByType.get(tp);
                    if (list) {
                        for (const item of list) {
                            if (!usedOld.has(item.ov)) {
                                usedOld.add(item.ov);
                                return item.d;
                            }
                        }
                    }
                    return null;
                };
                const idMap = {};
                const nextOverlays = serializedLayers.map((layer, i) => {
                    const clone = JSON.parse(JSON.stringify(layer));
                    const oldId = clone.id;
                    clone.id = 'ov_' + Date.now() + '_' + Math.random().toString(36).slice(2, 8);
                    if (oldId) idMap[oldId] = clone.id;
                    if (!clone.fixed_text) {
                        const indexedOv = oldOverlays[i];
                        let tData = null;
                        if (indexedOv && !usedOld.has(indexedOv) && indexedOv.type === clone.type) {
                            tData = extractText(indexedOv);
                            if (tData) usedOld.add(indexedOv);
                        }
                        if (!tData) tData = nextText(clone.type);
                        if (tData) {
                            Object.assign(clone, tData);
                        }
                    }
                    return clone;
                });
                const firstScroll = nextOverlays.find(o => o.type === 'scroll');
                nextOverlays.forEach((ov) => {
                    if (ov.bind_scroll_overlay_id) {
                        if (idMap[ov.bind_scroll_overlay_id]) {
                            ov.bind_scroll_overlay_id = idMap[ov.bind_scroll_overlay_id];
                        } else if (firstScroll) {
                            ov.bind_scroll_overlay_id = firstScroll.id;
                        }
                    }
                });
                task.overlays = nextOverlays;
                syncedCount++;
            });
            return syncedCount;
        } catch (e) {
            console.warn('[FlowCue] syncUpdatedPresetToMatchingTasks error:', e);
            return 0;
        }
    }

    function installOverlayPresetUpdateFix() {
        // 1. 防止 initBuiltinOverlayGroupPresets 在启动时把用户更新过的同名预设覆盖回初始内置参数
        if (typeof window.initBuiltinOverlayGroupPresets === 'function' && !window.initBuiltinOverlayGroupPresets._flowcuePatched) {
            const origInitBuiltin = window.initBuiltinOverlayGroupPresets;
            const wrappedInitBuiltin = function () {
                let userModifiedMap = {};
                try {
                    const existing = JSON.parse(localStorage.getItem('reels_overlay_group_presets') || '{}');
                    for (const [k, v] of Object.entries(existing)) {
                        if (v && typeof v === 'object' && !Array.isArray(v) && (v.meta?.userModified || v.updatedAt)) {
                            userModifiedMap[k] = v;
                        }
                    }
                } catch (_) {}
                const res = origInitBuiltin.apply(this, arguments);
                try {
                    if (Object.keys(userModifiedMap).length > 0) {
                        const after = JSON.parse(localStorage.getItem('reels_overlay_group_presets') || '{}');
                        let restored = false;
                        for (const [k, savedVal] of Object.entries(userModifiedMap)) {
                            after[k] = savedVal;
                            if (window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS && window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS[k] && Array.isArray(savedVal.layers)) {
                                window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS[k] = savedVal.layers;
                            }
                            restored = true;
                        }
                        if (restored) {
                            localStorage.setItem('reels_overlay_group_presets', JSON.stringify(after));
                        }
                    }
                } catch (_) {}
                return res;
            };
            wrappedInitBuiltin._flowcuePatched = true;
            window.initBuiltinOverlayGroupPresets = wrappedInitBuiltin;
        }

        // 2. 同步内存中的 REELS_BUILTIN_OVERLAY_GROUP_PRESETS 与用户已修改的预设，确保任何地方读取都能拿到最新更新的预设
        try {
            if (window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS) {
                const stored = JSON.parse(localStorage.getItem('reels_overlay_group_presets') || '{}');
                for (const [k, v] of Object.entries(stored)) {
                    if (v && typeof v === 'object' && !Array.isArray(v) && Array.isArray(v.layers) && (v.meta?.userModified || v.updatedAt)) {
                        if (window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS[k]) {
                            window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS[k] = v.layers;
                        }
                    }
                }
            }
        } catch (_) {}

        // 3. 钩住 reelsSelectTask：切换任务时自动将右侧「覆层组预设」下拉框同步为当前任务的 _overlayPresetName
        if (typeof window.reelsSelectTask === 'function' && !window.reelsSelectTask._flowcuePresetSyncWrapped) {
            const origSelectTask = window.reelsSelectTask;
            const wrappedSelectTask = function (idx) {
                const res = origSelectTask.apply(this, arguments);
                try {
                    const task = window._reelsState?.tasks?.[idx];
                    const panel = window._reelsState?.overlayPanel;
                    const select = document.querySelector('#rop-group-preset-select');
                    const presetName = task?._overlayPresetName || '';
                    if (panel) panel._activePresetName = presetName;
                    if (select) {
                        if (presetName && !Array.from(select.options || []).some(o => o.value === presetName)) {
                            panel?._refreshOverlayGroupPresetSelect?.();
                        }
                        select.value = presetName;
                    }
                    // 当 V2 独立预览开启时，立即释放隐藏的旧预览 <video>/<audio>，防止双重解码器与 local-media:// 争抢句柄导致 bg-video 报错黑屏
                    if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.isOpen === 'function' && window.ReelsPreviewV2.isOpen()) {
                        for (const legId of ['reels-preview-video', 'reels-preview-audio', 'reels-preview-fade-video']) {
                            try {
                                const el = document.getElementById(legId);
                                if (el) {
                                    if (typeof el.pause === 'function') el.pause();
                                    if (el.getAttribute && el.getAttribute('src')) {
                                        el.removeAttribute('src');
                                        if (typeof el.load === 'function') el.load();
                                    }
                                }
                            } catch (_) {}
                        }
                    }
                } catch (_) {}
                return res;
            };
            wrappedSelectTask._flowcuePresetSyncWrapped = true;
            window.reelsSelectTask = wrappedSelectTask;
            try { reelsSelectTask = wrappedSelectTask; } catch (_) {}
        }

        // 4. 增强 ReelsOverlayPanel 原型与实例方法
        const PanelProto = window.ReelsOverlayPanel?.prototype || (window._reelsState?.overlayPanel ? Object.getPrototypeOf(window._reelsState.overlayPanel) : null);
        if (PanelProto && !PanelProto._flowcuePresetUpdatePatched) {
            PanelProto._flowcuePresetUpdatePatched = true;

            // (a) _loadOverlayGroupPreset：加载预设后同步任务引用与 _overlayPresetName
            const origLoadPreset = PanelProto._loadOverlayGroupPreset;
            if (typeof origLoadPreset === 'function') {
                PanelProto._loadOverlayGroupPreset = async function (specificMode = null) {
                    const select = this.container?.querySelector('#rop-group-preset-select') || document.querySelector('#rop-group-preset-select');
                    const chosenName = select ? select.value : '';
                    const res = await origLoadPreset.call(this, specificMode);
                    if (chosenName) {
                        this._activePresetName = chosenName;
                        if (select) select.value = chosenName;
                        if (!this.videoCanvas?.scopedTask && window._reelsState) {
                            const task = window._reelsState.tasks?.[window._reelsState.selectedIdx];
                            if (task) {
                                task._overlayPresetName = chosenName;
                                if (typeof window._syncCurrentOverlayEditorToSelectedTask === 'function') {
                                    window._syncCurrentOverlayEditorToSelectedTask();
                                } else if (this.videoCanvas?.overlayMgr?.overlays) {
                                    task.overlays = this.videoCanvas.overlayMgr.overlays;
                                }
                                if (typeof window._batchAutoSave === 'function') window._batchAutoSave();
                            }
                        }
                    }
                    return res;
                };
            }

            // (b) _applyPresetFromGallery：从预设库选择应用预设后，必须同步下拉框选中项与当前任务 overlays 引用
            const origApplyFromGallery = PanelProto._applyPresetFromGallery;
            if (typeof origApplyFromGallery === 'function') {
                PanelProto._applyPresetFromGallery = async function (presetData, mode, presetName = '') {
                    const resolvedName = presetName || presetData?.name || '';
                    const ok = await origApplyFromGallery.call(this, presetData, mode, resolvedName);
                    if (ok && resolvedName) {
                        this._activePresetName = resolvedName;
                        const select = this.container?.querySelector('#rop-group-preset-select') || document.querySelector('#rop-group-preset-select');
                        if (select) {
                            if (!Array.from(select.options || []).some(o => o.value === resolvedName)) {
                                this._refreshOverlayGroupPresetSelect?.();
                            }
                            select.value = resolvedName;
                        }
                        if (!this.videoCanvas?.scopedTask && window._reelsState) {
                            const task = window._reelsState.tasks?.[window._reelsState.selectedIdx];
                            if (task) {
                                task._overlayPresetName = resolvedName;
                                if (typeof window._syncCurrentOverlayEditorToSelectedTask === 'function') {
                                    window._syncCurrentOverlayEditorToSelectedTask();
                                } else if (this.videoCanvas?.overlayMgr?.overlays) {
                                    task.overlays = this.videoCanvas.overlayMgr.overlays;
                                }
                                if (typeof window._batchAutoSave === 'function') window._batchAutoSave();
                            }
                        }
                    }
                    return ok;
                };
            }

            // (c) _updateOverlayGroupPreset：支持直接覆盖更新任何已选预设（含内置预设及预设库加载的预设）
            PanelProto._updateOverlayGroupPreset = async function () {
                const select = this.container?.querySelector('#rop-group-preset-select') || document.querySelector('#rop-group-preset-select');
                const activeTask = (!this.videoCanvas?.scopedTask && window._reelsState)
                    ? window._reelsState.tasks?.[window._reelsState.selectedIdx]
                    : null;
                const name = (select && select.value) || this._activePresetName || activeTask?._overlayPresetName || '';
                if (!name) {
                    alert('请先在「覆层组预设」下拉框或预设库中选择一个预设，再点击更新');
                    return;
                }
                if (select && select.value !== name) {
                    select.value = name;
                }
                if (!confirm(`确定要使用当前画布的图层覆盖更新预设 "${name}" 吗？`)) {
                    return;
                }
                await this._executeSavePreset(name, true);
            };

            // (c2) _syncToOverlay：当覆层含单段 display_ranges 时，面板修改起止时间同步更新 display_ranges[0]
            const origSyncToOverlay = PanelProto._syncToOverlay;
            if (typeof origSyncToOverlay === 'function') {
                PanelProto._syncToOverlay = function () {
                    const res = origSyncToOverlay.apply(this, arguments);
                    try {
                        const ov = this._selectedOv;
                        if (ov && Array.isArray(ov.display_ranges) && ov.display_ranges.length === 1) {
                            const s = Number(ov.start);
                            const e = Number(ov.end);
                            if (Number.isFinite(s)) ov.display_ranges[0].start = s;
                            if (Number.isFinite(e)) ov.display_ranges[0].end = e;
                        }
                    } catch (_) {}
                    return res;
                };
            }

            // (d) _executeSavePreset：保存/更新前先将面板输入框最新值同步到覆层对象，修复 local-media:// 媒体打包失败，并持久化 userModified 标记与立即双备份
            const origExecuteSave = PanelProto._executeSavePreset;
            if (typeof origExecuteSave === 'function') {
                PanelProto._executeSavePreset = async function (name, isUpdate = false, category = '') {
                    try {
                        if (this._selectedOv && typeof this._syncToOverlay === 'function') {
                            this._syncToOverlay();
                        }
                        if (!this.videoCanvas?.scopedTask && typeof window._syncCurrentOverlayEditorToSelectedTask === 'function') {
                            window._syncCurrentOverlayEditorToSelectedTask();
                        }
                    } catch (_) {}

                    // 更新已有预设时，若原预设已经是 linked（保留原路径），直接沿用 linked，避免二次弹窗或打包中断更新
                    const existingPresetsBefore = this._getOverlayGroupPresets?.() || {};
                    const existingMetaStorage = existingPresetsBefore[name]?.meta?.mediaStorage;
                    const origDialog = this._showPresetMediaStorageDialog;
                    if (isUpdate && (existingMetaStorage === 'linked' || existingMetaStorage === 'packaged')) {
                        this._showPresetMediaStorageDialog = async () => existingMetaStorage;
                    }

                    // 包装 saveOverlayPresetAssets：将 local-media:// 转为标准 file://，且万一复制失败自动回退为保留原路径而不中断预设保存
                    const api = window.electronAPI;
                    const origSaveAssets = api?.saveOverlayPresetAssets;
                    if (api && typeof origSaveAssets === 'function' && !origSaveAssets._flowcueSafeWrapped) {
                        const safeSaveAssets = async function (presetObj) {
                            try {
                                const cloned = JSON.parse(JSON.stringify(presetObj || {}));
                                if (Array.isArray(cloned.layers)) {
                                    for (const layer of cloned.layers) {
                                        if (layer && typeof layer.content === 'string' && /^local-media:\/\//i.test(layer.content)) {
                                            const hashIdx = layer.content.indexOf('#');
                                            const clean = hashIdx !== -1 ? layer.content.slice(0, hashIdx) : layer.content;
                                            layer.content = clean.replace(/^local-media:/i, 'file:');
                                        }
                                    }
                                }
                                const r = await origSaveAssets.call(this, cloned);
                                if (r && r.ok) return r;
                                console.warn('[FlowCue] saveOverlayPresetAssets fallback to linked:', r?.error);
                            } catch (err) {
                                console.warn('[FlowCue] saveOverlayPresetAssets exception fallback to linked:', err);
                            }
                            const fallbackPreset = JSON.parse(JSON.stringify(presetObj || {}));
                            fallbackPreset.meta = { ...(fallbackPreset.meta || {}), mediaStorage: 'linked', packagedMediaCount: 0 };
                            return { ok: true, preset: fallbackPreset, copied: 0 };
                        };
                        safeSaveAssets._flowcueSafeWrapped = true;
                        try { api.saveOverlayPresetAssets = safeSaveAssets; } catch (_) {}
                    }

                    try {
                        await origExecuteSave.call(this, name, isUpdate, category);
                    } finally {
                        if (this._showPresetMediaStorageDialog !== origDialog) {
                            this._showPresetMediaStorageDialog = origDialog;
                        }
                    }

                    try {
                        this._activePresetName = name;
                        const presets = this._getOverlayGroupPresets();
                        if (presets && presets[name]) {
                            presets[name].updatedAt = new Date().toISOString();
                            presets[name].meta = presets[name].meta || {};
                            presets[name].meta.userModified = true;
                            if (window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS && window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS[name] && Array.isArray(presets[name].layers)) {
                                window.REELS_BUILTIN_OVERLAY_GROUP_PRESETS[name] = presets[name].layers;
                            }
                            this._setOverlayGroupPresets(presets);
                        }
                        const activeTask = (!this.videoCanvas?.scopedTask && window._reelsState)
                            ? window._reelsState.tasks?.[window._reelsState.selectedIdx]
                            : null;
                        if (activeTask) {
                            activeTask._overlayPresetName = name;
                        }
                        if (isUpdate && presets?.[name]?.layers) {
                            syncUpdatedPresetToMatchingTasks(name, presets[name].layers, activeTask);
                        }
                        if (typeof window._batchAutoSave === 'function') window._batchAutoSave();
                        schedulePresetBackupToDisk(20);
                    } catch (e) {
                        console.warn('[FlowCue] Post _executeSavePreset sync warning:', e);
                    }
                };
            }
        }

        // 5. 确保已创建的 overlayPanel 实例绑定好 onOverlayChange 链与下拉框监听
        const livePanel = window._reelsState?.overlayPanel;
        if (livePanel && livePanel.videoCanvas && !livePanel.videoCanvas._flowcueOnOverlayChangeChained) {
            const prevOnChange = livePanel.videoCanvas.onOverlayChange;
            livePanel.videoCanvas.onOverlayChange = function (ov) {
                if (typeof prevOnChange === 'function') {
                    prevOnChange.call(this, ov);
                }
                try {
                    if (typeof window._syncCurrentOverlayEditorToSelectedTask === 'function') {
                        window._syncCurrentOverlayEditorToSelectedTask();
                    }
                    const selIdx = window._reelsState?.selectedIdx;
                    if (selIdx >= 0 && window._reelsState?.tasks?.[selIdx]) {
                        if (typeof window._updateTimelineForTask === 'function') {
                            window._updateTimelineForTask(window._reelsState.tasks[selIdx]);
                        }
                    }
                    if (typeof window.reelsUpdatePreview === 'function') {
                        window.reelsUpdatePreview();
                    }
                } catch (_) {}
            };
            livePanel.videoCanvas._flowcueOnOverlayChangeChained = true;
        }

        const presetSelect = document.querySelector('#rop-group-preset-select');
        if (presetSelect && presetSelect.dataset.flowcueActiveBound !== '1') {
            presetSelect.dataset.flowcueActiveBound = '1';
            presetSelect.addEventListener('change', () => {
                if (window._reelsState?.overlayPanel) {
                    window._reelsState.overlayPanel._activePresetName = presetSelect.value || '';
                }
            });
        }
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 5C. 修复字幕预设导出/导入：保留全部同名外预设（禁止跨名指纹去重）+ 保留分组 + 原生保存对话框
    // ═══════════════════════════════════════════════════════════════════════
    function _loadRawSubtitlePresetStore() {
        try {
            const raw = localStorage.getItem('reels_subtitle_presets');
            if (!raw) return { default: {}, presets: {}, presetGroups: {} };
            const parsed = JSON.parse(raw);
            if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
                return { default: {}, presets: {}, presetGroups: {} };
            }
            return {
                default: (parsed.default && typeof parsed.default === 'object' && !Array.isArray(parsed.default)) ? { ...parsed.default } : {},
                presets: (parsed.presets && typeof parsed.presets === 'object' && !Array.isArray(parsed.presets)) ? { ...parsed.presets } : {},
                presetGroups: (parsed.presetGroups && typeof parsed.presetGroups === 'object' && !Array.isArray(parsed.presetGroups)) ? { ...parsed.presetGroups } : {},
            };
        } catch (_) {
            return { default: {}, presets: {}, presetGroups: {} };
        }
    }

    function _saveRawSubtitlePresetStore(data) {
        const json = JSON.stringify(data);
        localStorage.setItem('reels_subtitle_presets', json);
        try { window.dispatchEvent(new Event('videokit-presets-updated')); } catch (_) {}
        schedulePresetBackupToDisk(30);
        return true;
    }

    function _fallbackStableStyleString(obj) {
        const sortVal = (v) => {
            if (Array.isArray(v)) return v.map(sortVal);
            if (!v || typeof v !== 'object') return v;
            const out = {};
            for (const k of Object.keys(v).sort()) out[k] = sortVal(v[k]);
            return out;
        };
        return JSON.stringify(sortVal(obj || {}));
    }

    function _buildTimestampedSubtitlePresetFilename() {
        const d = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        return `subtitle_presets_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.json`;
    }

    function installSubtitlePresetExportImportFix() {
        const engine = window.ReelsStyleEngine;
        if (engine) {
            const safeExtract = (style) => (typeof engine.extractStyleKeys === 'function' ? engine.extractStyleKeys(style) : (style && typeof style === 'object' ? JSON.parse(JSON.stringify(style)) : {}));
            const safeFingerprint = (style) => (typeof engine.subtitleStyleFingerprint === 'function' ? engine.subtitleStyleFingerprint(style) : _fallbackStableStyleString(style));
            const maxPresets = Number(engine.MAX_PRESETS) > 0 ? Number(engine.MAX_PRESETS) : 500;

            if (typeof engine.exportSubtitlePresets !== 'function' || !engine.exportSubtitlePresets._flowcuePatched) {
                const patchedExport = function () {
                    const data = _loadRawSubtitlePresetStore();
                    const userPresets = data.presets || {};
                    return JSON.stringify({
                        default: data.default || {},
                        presets: userPresets,
                        presetGroups: data.presetGroups || {},
                        exportedAt: new Date().toISOString(),
                        presetCount: Object.keys(userPresets).length,
                    }, null, 2);
                };
                patchedExport._flowcuePatched = true;
                engine.exportSubtitlePresets = patchedExport;
            }

            if (typeof engine.prepareSubtitlePresetBatchImport !== 'function' || !engine.prepareSubtitlePresetBatchImport._flowcuePatched) {
                const patchedPrepare = function (bundles, existingPresets = {}) {
                    const result = {
                        payload: { presets: {}, presetGroups: {} },
                        duplicates: [],
                        batchConflicts: [],
                        conflicts: [],
                        invalid: [],
                    };
                    const selectedNames = new Map();
                    const safeExisting = (existingPresets && typeof existingPresets === 'object') ? existingPresets : {};

                    for (const bundle of Array.isArray(bundles) ? bundles : []) {
                        const source = String(bundle?.source || '未命名文件');
                        const incoming = bundle?.data;
                        if (!incoming || typeof incoming !== 'object' || Array.isArray(incoming)
                            || !incoming.presets || typeof incoming.presets !== 'object' || Array.isArray(incoming.presets)) {
                            result.invalid.push(source);
                            continue;
                        }
                        if (!result.payload.default && incoming.default && typeof incoming.default === 'object' && !Array.isArray(incoming.default)) {
                            result.payload.default = safeExtract(incoming.default);
                        }
                        const incomingGroups = (incoming.presetGroups && typeof incoming.presetGroups === 'object' && !Array.isArray(incoming.presetGroups))
                            ? incoming.presetGroups
                            : {};
                        for (const [rawName, style] of Object.entries(incoming.presets)) {
                            const name = String(rawName || '').trim();
                            if (!name || !style || typeof style !== 'object' || Array.isArray(style)) {
                                result.invalid.push(`${source}: ${name || '空名称'}`);
                                continue;
                            }
                            const normalized = safeExtract(style);
                            const fingerprint = safeFingerprint(normalized);
                            // 仅按预设名称去重，禁止跨名称按样式指纹吞掉不同人物的预设
                            if (selectedNames.has(name)) {
                                if (selectedNames.get(name) === fingerprint) result.duplicates.push(name);
                                else result.batchConflicts.push(name);
                                continue;
                            }
                            selectedNames.set(name, fingerprint);
                            result.payload.presets[name] = normalized;
                            const grp = String(incomingGroups[rawName] ?? incomingGroups[name] ?? '').trim();
                            if (grp) result.payload.presetGroups[name] = grp;
                        }
                    }

                    for (const [name, style] of Object.entries({ ...result.payload.presets })) {
                        const fingerprint = safeFingerprint(style);
                        if (Object.prototype.hasOwnProperty.call(safeExisting, name)) {
                            if (safeFingerprint(safeExisting[name]) === fingerprint) {
                                delete result.payload.presets[name];
                                delete result.payload.presetGroups[name];
                                result.duplicates.push(name);
                            } else {
                                result.conflicts.push(name);
                            }
                        }
                    }
                    return result;
                };
                patchedPrepare._flowcuePatched = true;
                engine.prepareSubtitlePresetBatchImport = patchedPrepare;
            }

            if (typeof engine.importSubtitlePresets !== 'function' || !engine.importSubtitlePresets._flowcuePatched) {
                const patchedImport = function (jsonString, overwriteConflicts = false) {
                    const result = { added: [], conflicts: [], skipped: [], duplicates: [] };
                    try {
                        const incoming = typeof jsonString === 'string' ? JSON.parse(jsonString) : jsonString;
                        if (!incoming || typeof incoming !== 'object' || Array.isArray(incoming)) return result;
                        const data = _loadRawSubtitlePresetStore();
                        if (incoming.default && typeof incoming.default === 'object' && !Array.isArray(incoming.default)) {
                            data.default = safeExtract(incoming.default);
                        }
                        const presets = data.presets || {};
                        const presetGroups = data.presetGroups || {};
                        const incomingGroups = (incoming.presetGroups && typeof incoming.presetGroups === 'object' && !Array.isArray(incoming.presetGroups))
                            ? incoming.presetGroups
                            : {};

                        for (const [rawName, style] of Object.entries(incoming.presets || {})) {
                            const name = String(rawName || '').trim();
                            if (!name || !style || typeof style !== 'object' || Array.isArray(style)) {
                                result.skipped.push(name || String(rawName || ''));
                                continue;
                            }
                            const normalizedStyle = safeExtract(style);
                            const fingerprint = safeFingerprint(normalizedStyle);
                            const incomingGroup = String(incomingGroups[rawName] ?? incomingGroups[name] ?? '').trim();

                            if (Object.prototype.hasOwnProperty.call(presets, name)) {
                                if (safeFingerprint(presets[name]) === fingerprint) {
                                    if (incomingGroup && !presetGroups[name]) {
                                        presetGroups[name] = incomingGroup;
                                    }
                                    result.duplicates.push(name);
                                } else if (overwriteConflicts) {
                                    presets[name] = normalizedStyle;
                                    if (incomingGroup) presetGroups[name] = incomingGroup;
                                    else if (!presetGroups[name]) presetGroups[name] = '我的预设';
                                    result.conflicts.push(name);
                                } else {
                                    result.skipped.push(name);
                                }
                                continue;
                            }

                            if (Object.keys(presets).length >= maxPresets) {
                                result.skipped.push(name);
                                continue;
                            }
                            presets[name] = normalizedStyle;
                            presetGroups[name] = incomingGroup || '我的预设';
                            result.added.push(name);
                        }

                        data.presets = presets;
                        data.presetGroups = presetGroups;
                        _saveRawSubtitlePresetStore(data);
                    } catch (e) {
                        console.error('[FlowCue] 导入字幕预设失败:', e);
                    }
                    return result;
                };
                patchedImport._flowcuePatched = true;
                engine.importSubtitlePresets = patchedImport;
            }
        }

        if (typeof window.reelsExportPresets !== 'function' || !window.reelsExportPresets._flowcuePatched) {
            const patchedReelsExportPresets = async function () {
                if (!window.ReelsStyleEngine || typeof window.ReelsStyleEngine.exportSubtitlePresets !== 'function') return;
                try { schedulePresetBackupToDisk(10); } catch (_) {}
                const json = window.ReelsStyleEngine.exportSubtitlePresets();
                let presetCount = 0;
                try {
                    const parsed = JSON.parse(json);
                    presetCount = Object.keys(parsed?.presets || {}).length;
                } catch (_) {}
                const filename = _buildTimestampedSubtitlePresetFilename();

                // 优先走 Electron 原生保存对话框，避免固定文件名静默写入下载目录导致发错旧文件
                if (window.electronAPI && typeof window.electronAPI.saveFile === 'function') {
                    try {
                        const res = await window.electronAPI.saveFile({
                            title: '导出最新字幕预设 (JSON)',
                            defaultPath: filename,
                            filters: [{ name: '字幕预设 JSON (*.json)', extensions: ['json'] }],
                            content: json,
                        });
                        if (res && res.canceled) return;
                        if (res && (res.success || res.ok) && res.filePath) {
                            const msg = `✅ 已导出最新字幕预设 ${presetCount} 套：\n${res.filePath}`;
                            if (typeof showToast === 'function') showToast(`已导出最新字幕预设 ${presetCount} 套`, 'success', 4500);
                            else if (typeof alert === 'function') alert(msg);
                            return;
                        }
                    } catch (err) {
                        console.warn('[FlowCue] electronAPI.saveFile 导出字幕预设失败，尝试回退:', err);
                    }
                }

                // 其次走 FlowCue 本地控制端口保存对话框
                if (CTRL_PORT > 0 && typeof fetch === 'function') {
                    try {
                        const resp = await fetch(`http://127.0.0.1:${CTRL_PORT}/save-export-subtitle-presets`, {
                            method: 'POST',
                            headers: buildCtrlHeaders(),
                            body: JSON.stringify({ content: json, defaultName: filename }),
                        });
                        const data = await resp.json().catch(() => null);
                        if (data && data.canceled) return;
                        if (data && data.ok && data.filePath) {
                            const msg = `✅ 已导出最新字幕预设 ${presetCount} 套：\n${data.filePath}`;
                            if (typeof showToast === 'function') showToast(`已导出最新字幕预设 ${presetCount} 套`, 'success', 4500);
                            else if (typeof alert === 'function') alert(msg);
                            return;
                        }
                    } catch (err) {
                        console.warn('[FlowCue] CTRL_PORT 保存字幕预设失败，尝试 Blob 下载:', err);
                    }
                }

                // 最后兜底：浏览器 Blob 下载，延迟释放 URL，严禁同步 revokeObjectURL
                const blob = new Blob([json], { type: 'application/json' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = filename;
                a.style.display = 'none';
                document.body.appendChild(a);
                a.click();
                setTimeout(() => {
                    try { a.remove(); } catch (_) {}
                }, 100);
                setTimeout(() => {
                    try { URL.revokeObjectURL(url); } catch (_) {}
                }, 60000);
            };
            patchedReelsExportPresets._flowcuePatched = true;
            window.reelsExportPresets = patchedReelsExportPresets;
            try { reelsExportPresets = patchedReelsExportPresets; } catch (_) {}
        }
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 6. 批量Reels 批量导出标题和覆层预设名称 (支持复制两列 TSV / 单独整列 / 保存文件)
    // ═══════════════════════════════════════════════════════════════════════
    function extractTaskExportRow(task, idx) {
        if (!task) {
            return { index: idx + 1, exportTitle: '', overlayTitle: '', bestTitle: '', overlayPreset: '', subtitlePreset: '' };
        }
        const rawExportName = String(
            task.customExportName ||
            task.baseName ||
            (task.fileName ? String(task.fileName).replace(/\.[^.]+$/, '') : '') ||
            `任务_${idx + 1}`
        ).trim();

        let overlayTitle = '';
        if (Array.isArray(task.overlays)) {
            for (const ov of task.overlays) {
                if (!ov || ov.fixed_text) continue;
                if ((ov.type === 'textcard' || !ov.type || ov.type === '') && String(ov.title_text || '').trim()) {
                    overlayTitle = String(ov.title_text || '').replace(/\r?\n/g, ' ').trim();
                    break;
                }
                if (ov.type === 'scroll' && String(ov.scroll_title || '').trim()) {
                    overlayTitle = String(ov.scroll_title || '').replace(/\r?\n/g, ' ').trim();
                    break;
                }
            }
        }
        const bestTitle = overlayTitle || rawExportName;
        const overlayPreset = String(task._overlayPresetName || '').trim();
        const subtitlePreset = String(task._subtitlePreset || '').trim();
        return {
            index: idx + 1,
            exportTitle: rawExportName,
            overlayTitle,
            bestTitle,
            overlayPreset,
            subtitlePreset,
        };
    }

    function openExportTitlesAndPresetsModal() {
        try {
            if (typeof window._applyBatchTableChanges === 'function') {
                window._applyBatchTableChanges();
            }
        } catch (_) {}

        const existing = document.getElementById('flowcue-export-titles-presets-modal');
        if (existing) existing.remove();

        const allTasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
        if (allTasks.length === 0) {
            if (typeof showToast === 'function') {
                showToast('⚠️ 当前批量Reels中没有任务可导出！', 'warning', 2600);
            }
            return;
        }

        const selectedIndices = (typeof window._getSelectedIndices === 'function') ? window._getSelectedIndices() : [];
        const hasSelection = Array.isArray(selectedIndices) && selectedIndices.length > 0;

        const overlay = document.createElement('div');
        overlay.id = 'flowcue-export-titles-presets-modal';
        overlay.style.cssText = 'position:fixed;inset:0;z-index:100020;background:rgba(0,0,0,0.72);backdrop-filter:blur(4px);display:flex;align-items:center;justify-content:center;padding:20px;';

        const modal = document.createElement('div');
        modal.style.cssText = 'width:760px;max-width:95vw;max-height:88vh;background:#16192b;border:1px solid rgba(129,140,248,0.45);border-radius:12px;box-shadow:0 20px 60px rgba(0,0,0,0.75);display:flex;flex-direction:column;color:#e2e8f0;font-family:"Microsoft YaHei",system-ui,sans-serif;overflow:hidden;';

        modal.innerHTML = `
            <div style="display:flex;align-items:center;justify-content:space-between;padding:14px 18px;background:linear-gradient(90deg,rgba(79,70,229,0.28),rgba(30,41,59,0.6));border-bottom:1px solid rgba(255,255,255,0.1);">
                <div style="display:flex;align-items:center;gap:8px;font-size:15px;font-weight:800;color:#c7d2fe;">
                    <span>📤 批量导出标题与覆层预设名称</span>
                    <span id="fc-exp-count-badge" style="font-size:12px;font-weight:600;padding:2px 8px;border-radius:10px;background:rgba(99,102,241,0.25);color:#a5b4fc;">共 ${allTasks.length} 条</span>
                </div>
                <button type="button" id="fc-exp-close-top" style="background:none;border:none;color:#94a3b8;font-size:18px;cursor:pointer;padding:2px 6px;">✕</button>
            </div>
            <div style="padding:14px 18px;display:flex;flex-direction:column;gap:10px;flex:1;min-height:0;overflow:auto;">
                <div style="display:flex;flex-wrap:wrap;gap:12px;align-items:center;background:rgba(15,23,42,0.65);padding:10px 12px;border-radius:8px;border:1px solid rgba(255,255,255,0.08);font-size:12px;">
                    <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
                        <span style="color:#94a3b8;font-weight:600;">导出范围：</span>
                        <select id="fc-exp-scope" style="background:#0f172a;color:#e2e8f0;border:1px solid #334155;border-radius:5px;padding:4px 8px;font-size:12px;">
                            <option value="all">全部任务 (${allTasks.length} 条)</option>
                            ${hasSelection ? `<option value="selected" selected>仅勾选任务 (${selectedIndices.length} 条)</option>` : ''}
                        </select>
                    </label>
                    <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
                        <span style="color:#94a3b8;font-weight:600;">标题来源：</span>
                        <select id="fc-exp-title-src" style="background:#0f172a;color:#e2e8f0;border:1px solid #334155;border-radius:5px;padding:4px 8px;font-size:12px;">
                            <option value="auto">智能优先 (有覆层标题用覆层标题，否则用导出命名)</option>
                            <option value="export">导出命名 / 任务文件名</option>
                            <option value="overlay">仅覆层卡片标题 (title)</option>
                        </select>
                    </label>
                    <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
                        <span style="color:#94a3b8;font-weight:600;">导出列格式：</span>
                        <select id="fc-exp-cols" style="background:#0f172a;color:#e2e8f0;border:1px solid #334155;border-radius:5px;padding:4px 8px;font-size:12px;">
                            <option value="title_overlay">标题 + 覆层预设名称 (两列，可直贴 Excel)</option>
                            <option value="full">导出命名 + 覆层标题 + 覆层预设 + 字幕模版 (四列)</option>
                            <option value="only_title">仅标题 (单列)</option>
                            <option value="only_overlay">仅覆层预设名称 (单列)</option>
                        </select>
                    </label>
                    <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;user-select:none;">
                        <input type="checkbox" id="fc-exp-header" style="width:14px;height:14px;accent-color:#6366f1;cursor:pointer;" />
                        <span>包含表头行</span>
                    </label>
                </div>
                <textarea id="fc-exp-textarea" spellcheck="false" style="width:100%;height:300px;flex:1;resize:vertical;background:#0b0f19;color:#e2e8f0;border:1px solid #334155;border-radius:8px;padding:10px 12px;font-family:Consolas,Monaco,'Microsoft YaHei',monospace;font-size:12px;line-height:1.55;box-sizing:border-box;white-space:pre;overflow:auto;"></textarea>
                <div style="font-size:11px;color:#94a3b8;">
                    💡 提示：两列模式使用 Tab 分隔，复制后可在 Excel / 飞书表格 / Google Sheets 中直接粘贴成两列；单列模式可直接粘贴回批量表格对应列。
                </div>
            </div>
            <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:12px 18px;background:#0f172a;border-top:1px solid rgba(255,255,255,0.08);">
                <div style="display:flex;flex-wrap:wrap;gap:8px;">
                    <button type="button" id="fc-exp-copy-both" style="padding:7px 14px;border-radius:6px;border:none;background:linear-gradient(135deg,#4f46e5,#4338ca);color:#fff;font-weight:700;font-size:12px;cursor:pointer;">📋 复制当前预览内容</button>
                    <button type="button" id="fc-exp-copy-titles" style="padding:7px 12px;border-radius:6px;border:1px solid rgba(56,189,248,0.45);background:rgba(14,165,233,0.18);color:#7dd3fc;font-weight:700;font-size:12px;cursor:pointer;">📋 仅复制标题整列</button>
                    <button type="button" id="fc-exp-copy-presets" style="padding:7px 12px;border-radius:6px;border:1px solid rgba(245,158,11,0.45);background:rgba(245,158,11,0.18);color:#fde68a;font-weight:700;font-size:12px;cursor:pointer;">📋 仅复制覆层预设整列</button>
                    <button type="button" id="fc-exp-save-file" style="padding:7px 14px;border-radius:6px;border:1px solid rgba(34,197,94,0.45);background:rgba(22,163,74,0.22);color:#86efac;font-weight:700;font-size:12px;cursor:pointer;">💾 保存为文件 (.tsv/.txt/.csv)</button>
                </div>
                <button type="button" id="fc-exp-close-btn" style="padding:7px 16px;border-radius:6px;border:1px solid #475569;background:#1e293b;color:#cbd5e1;font-size:12px;cursor:pointer;">关闭</button>
            </div>
        `;

        overlay.appendChild(modal);
        document.body.appendChild(overlay);

        const scopeSel = modal.querySelector('#fc-exp-scope');
        const titleSrcSel = modal.querySelector('#fc-exp-title-src');
        const colsSel = modal.querySelector('#fc-exp-cols');
        const headerCb = modal.querySelector('#fc-exp-header');
        const textarea = modal.querySelector('#fc-exp-textarea');
        const countBadge = modal.querySelector('#fc-exp-count-badge');

        function getRowsData() {
            const scope = scopeSel ? scopeSel.value : 'all';
            const idxs = (scope === 'selected' && hasSelection)
                ? selectedIndices
                : allTasks.map((_, i) => i);
            return idxs.map(i => extractTaskExportRow(allTasks[i], i));
        }

        function resolveRowTitle(row) {
            const src = titleSrcSel ? titleSrcSel.value : 'auto';
            if (src === 'export') return row.exportTitle;
            if (src === 'overlay') return row.overlayTitle;
            return row.bestTitle;
        }

        function refreshPreview() {
            const rows = getRowsData();
            if (countBadge) countBadge.textContent = `共 ${rows.length} 条`;
            const mode = colsSel ? colsSel.value : 'title_overlay';
            const withHeader = !!(headerCb && headerCb.checked);
            const lines = [];
            if (withHeader) {
                if (mode === 'title_overlay') lines.push('标题\t覆层预设');
                else if (mode === 'full') lines.push('导出命名\t覆层标题\t覆层预设\t动态字幕模版');
                else if (mode === 'only_title') lines.push('标题');
                else if (mode === 'only_overlay') lines.push('覆层预设');
            }
            for (const r of rows) {
                const t = resolveRowTitle(r);
                if (mode === 'title_overlay') {
                    lines.push(`${t}\t${r.overlayPreset}`);
                } else if (mode === 'full') {
                    lines.push(`${r.exportTitle}\t${r.overlayTitle}\t${r.overlayPreset}\t${r.subtitlePreset}`);
                } else if (mode === 'only_title') {
                    lines.push(t);
                } else if (mode === 'only_overlay') {
                    lines.push(r.overlayPreset);
                }
            }
            textarea.value = lines.join('\n');
        }

        scopeSel?.addEventListener('change', refreshPreview);
        titleSrcSel?.addEventListener('change', refreshPreview);
        colsSel?.addEventListener('change', refreshPreview);
        headerCb?.addEventListener('change', refreshPreview);
        refreshPreview();

        const closeModal = () => overlay.remove();
        modal.querySelector('#fc-exp-close-top')?.addEventListener('click', closeModal);
        modal.querySelector('#fc-exp-close-btn')?.addEventListener('click', closeModal);
        overlay.addEventListener('click', (ev) => {
            if (ev.target === overlay) closeModal();
        });

        modal.querySelector('#fc-exp-copy-both')?.addEventListener('click', async () => {
            const txt = textarea.value || '';
            await writeClipboardTextSyncOrAsync(txt);
            if (typeof showToast === 'function') {
                showToast(`✅ 已复制 ${getRowsData().length} 条标题与预设数据到剪贴板！`, 'success', 2600);
            }
        });

        modal.querySelector('#fc-exp-copy-titles')?.addEventListener('click', async () => {
            const rows = getRowsData();
            const txt = rows.map(r => resolveRowTitle(r)).join('\n');
            await writeClipboardTextSyncOrAsync(txt);
            if (typeof showToast === 'function') {
                showToast(`✅ 已复制 ${rows.length} 条【标题】整列到剪贴板！`, 'success', 2600);
            }
        });

        modal.querySelector('#fc-exp-copy-presets')?.addEventListener('click', async () => {
            const rows = getRowsData();
            const txt = rows.map(r => r.overlayPreset).join('\n');
            await writeClipboardTextSyncOrAsync(txt);
            if (typeof showToast === 'function') {
                showToast(`✅ 已复制 ${rows.length} 条【覆层预设名称】整列到剪贴板！`, 'success', 2600);
            }
        });

        modal.querySelector('#fc-exp-save-file')?.addEventListener('click', async () => {
            const content = textarea.value || '';
            if (CTRL_PORT > 0) {
                try {
                    const resp = await fetch(`http://127.0.0.1:${CTRL_PORT}/save-export-titles-presets`, {
                        method: 'POST',
                        headers: buildCtrlHeaders(),
                        body: JSON.stringify({
                            content,
                            defaultName: '批量Reels_标题与覆层预设导出.tsv',
                        }),
                    });
                    const data = await resp.json();
                    if (data && data.ok && data.filePath) {
                        if (typeof showToast === 'function') {
                            showToast(`💾 已导出保存到: ${data.filePath}`, 'success', 3500);
                        }
                        return;
                    }
                    if (data && data.canceled) return;
                } catch (err) {
                    console.warn('[FlowCue] save-export-titles-presets failed:', err);
                }
            }
            // 浏览器下载兜底
            const blob = new Blob(['\uFEFF' + content], { type: 'text/tab-separated-values;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = '批量Reels_标题与覆层预设导出.tsv';
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        });
    }

    window.flowcueOpenExportTitlesAndPresetsModal = openExportTitlesAndPresetsModal;

    function ensureExportTitlesAndPresetsButtons() {
        // 1. 批量表格底部栏按钮（紧邻「自动调速/时长≤3分钟」左侧）
        const rbtFooter = document.querySelector('#reels-batch-table-overlay .rbt-footer');
        if (rbtFooter && !document.getElementById('flowcue-rbt-export-titles-presets-btn')) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.id = 'flowcue-rbt-export-titles-presets-btn';
            btn.className = 'rbt-btn';
            btn.textContent = '📤 批量导出标题与预设';
            btn.title = '一键批量导出所有任务的标题（导出命名/覆层标题）和覆层预设名称（支持复制两列到Excel或保存文件）';
            btn.style.cssText = 'padding:0 12px;height:28px;border-radius:6px;background:rgba(79,70,229,0.24);border:1px solid rgba(129,140,248,0.55);color:#c7d2fe;font-size:12px;font-weight:700;cursor:pointer;flex-shrink:0;';
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                openExportTitlesAndPresetsModal();
            });
            const applyBtn = rbtFooter.querySelector('#rbt-apply-btn');
            if (applyBtn) {
                rbtFooter.insertBefore(btn, applyBtn);
            } else {
                rbtFooter.appendChild(btn);
            }
        }

        // 2. 批量Reels 主界面顶部工具栏按钮（紧邻「📊 批量表格」按钮右侧）
        const openTableBtn = document.getElementById('reels-open-batch-table-btn');
        if (openTableBtn && openTableBtn.parentElement && !document.getElementById('flowcue-top-export-titles-presets-btn')) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.id = 'flowcue-top-export-titles-presets-btn';
            btn.className = 'btn btn-secondary btn-sm';
            btn.textContent = '📤 导出标题与预设';
            btn.title = '批量导出各任务的标题和覆层预设名称（支持一键复制成表格列或保存文件）';
            btn.style.cssText = 'padding:3px 9px;font-size:11px;font-weight:700;border-radius:5px;background:rgba(79,70,229,0.22);border:1px solid rgba(129,140,248,0.5);color:#c7d2fe;cursor:pointer;white-space:nowrap;';
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                openExportTitlesAndPresetsModal();
            });
            openTableBtn.insertAdjacentElement('afterend', btn);
        }
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 6B. 字幕样式组合 · 平均随机分配到已勾选任务（仅修改字幕样式，不动覆层/卡片/SRT）
    // ═══════════════════════════════════════════════════════════════════════
    const SUBTITLE_COMBOS_STORAGE_KEY = 'flowcue_subtitle_preset_combos';
    const SUBTITLE_ACTIVE_COMBO_STORAGE_KEY = 'flowcue_subtitle_preset_active_combo';

    function escapeHtmlText(str) {
        return String(str ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function _normalizeComboPresetList(list) {
        const seen = new Set();
        const out = [];
        for (const item of (Array.isArray(list) ? list : [])) {
            const clean = String(item ?? '').trim();
            if (!clean || seen.has(clean)) continue;
            seen.add(clean);
            out.push(clean);
        }
        return out;
    }

    function _shuffleArrayInPlace(arr, rng) {
        const rand = typeof rng === 'function' ? rng : Math.random;
        for (let i = arr.length - 1; i > 0; i--) {
            const j = Math.floor(rand() * (i + 1));
            const tmp = arr[i];
            arr[i] = arr[j];
            arr[j] = tmp;
        }
        return arr;
    }

    /**
     * 平均随机分配算法：
     * - 每轮完整打乱全部候选样式 pool 后再取用，确保每个样式出现次数严格为 floor(N/K) 或 ceil(N/K)（差值 ≤ 1）；
     * - 当 N <= K 时保证零重复；
     * - 当 avoidAdjacentDuplicate !== false 且 K >= 2 时，自动消除轮次边界及尾项的相邻重复。
     */
    function buildBalancedRandomSubtitleAssignments(presets, targetCount, options = {}) {
        const pool = _normalizeComboPresetList(presets);
        const K = pool.length;
        const N = Math.max(0, Math.floor(Number(targetCount) || 0));
        if (K === 0 || N <= 0) return [];

        const avoidAdjacent = options && options.avoidAdjacentDuplicate !== false;
        const rng = (options && typeof options.rng === 'function') ? options.rng : Math.random;

        const out = [];
        const fullRounds = Math.floor(N / K);
        const remainder = N % K;

        const appendRound = (slice) => {
            if (!slice.length) return;
            if (avoidAdjacent && K >= 2 && out.length > 0 && slice[0] === out[out.length - 1]) {
                if (slice.length >= 2) {
                    let swapIdx = -1;
                    for (let j = 1; j < slice.length; j++) {
                        if (slice[j] !== out[out.length - 1]) {
                            swapIdx = j;
                            break;
                        }
                    }
                    if (swapIdx > 0) {
                        const tmp = slice[0];
                        slice[0] = slice[swapIdx];
                        slice[swapIdx] = tmp;
                    }
                } else {
                    const lastItem = slice[0];
                    out.push(lastItem);
                    const lastPos = out.length - 1;
                    const prevVal = out[lastPos - 1];
                    for (let j = 0; j < lastPos - 1; j++) {
                        const cand = out[j];
                        if (cand === prevVal || cand === lastItem) continue;
                        if (j > 0 && out[j - 1] === lastItem) continue;
                        if (out[j + 1] === lastItem) continue;
                        out[j] = lastItem;
                        out[lastPos] = cand;
                        break;
                    }
                    return;
                }
            }
            for (const item of slice) out.push(item);
        };

        for (let r = 0; r < fullRounds; r++) {
            const round = _shuffleArrayInPlace(pool.slice(), rng);
            appendRound(round);
        }
        if (remainder > 0) {
            const tailRound = _shuffleArrayInPlace(pool.slice(), rng).slice(0, remainder);
            appendRound(tailRound);
        }
        return out;
    }

    function loadSubtitlePresetCombos() {
        const result = {};
        try {
            const raw = localStorage.getItem(SUBTITLE_COMBOS_STORAGE_KEY);
            if (!raw || !raw.trim()) return result;
            const parsed = JSON.parse(raw);
            if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return result;
            for (const [rawName, val] of Object.entries(parsed)) {
                const name = String(rawName || '').trim();
                if (!name || name === '__proto__' || name === 'constructor' || name === 'prototype') continue;
                if (Array.isArray(val)) {
                    result[name] = {
                        presets: _normalizeComboPresetList(val),
                        avoidAdjacentDuplicate: true,
                        updatedAt: '',
                    };
                } else if (val && typeof val === 'object') {
                    result[name] = {
                        presets: _normalizeComboPresetList(val.presets),
                        avoidAdjacentDuplicate: val.avoidAdjacentDuplicate !== false,
                        updatedAt: String(val.updatedAt || ''),
                    };
                }
            }
        } catch (_) {}
        return result;
    }

    function saveSubtitlePresetCombos(combosObj) {
        const clean = {};
        if (combosObj && typeof combosObj === 'object' && !Array.isArray(combosObj)) {
            for (const [rawName, val] of Object.entries(combosObj)) {
                const name = String(rawName || '').trim();
                if (!name || name === '__proto__' || name === 'constructor' || name === 'prototype') continue;
                if (val && typeof val === 'object') {
                    clean[name] = {
                        presets: _normalizeComboPresetList(Array.isArray(val) ? val : val.presets),
                        avoidAdjacentDuplicate: Array.isArray(val) ? true : (val.avoidAdjacentDuplicate !== false),
                        updatedAt: String(Array.isArray(val) ? new Date().toISOString() : (val.updatedAt || new Date().toISOString())),
                    };
                }
            }
        }
        try {
            localStorage.setItem(SUBTITLE_COMBOS_STORAGE_KEY, JSON.stringify(clean));
            schedulePresetBackupToDisk(60);
        } catch (_) {}
        return clean;
    }

    function getActiveSubtitlePresetCombo(combosObj) {
        const combos = (combosObj && typeof combosObj === 'object') ? combosObj : loadSubtitlePresetCombos();
        const names = Object.keys(combos);
        if (names.length === 0) return '';
        try {
            const saved = String(localStorage.getItem(SUBTITLE_ACTIVE_COMBO_STORAGE_KEY) || '').trim();
            if (saved && Object.prototype.hasOwnProperty.call(combos, saved)) return saved;
        } catch (_) {}
        return names[0];
    }

    function setActiveSubtitlePresetCombo(name) {
        const clean = String(name || '').trim();
        try {
            localStorage.setItem(SUBTITLE_ACTIVE_COMBO_STORAGE_KEY, clean);
            schedulePresetBackupToDisk(60);
        } catch (_) {}
        return clean;
    }

    function saveSubtitlePresetCombo(name, presets, options = {}) {
        const cleanName = String(name || '').trim();
        if (!cleanName) return { ok: false, error: '请输入组合名称' };
        const combos = loadSubtitlePresetCombos();
        const avoidAdjacent = options && typeof options.avoidAdjacentDuplicate === 'boolean'
            ? options.avoidAdjacentDuplicate
            : (combos[cleanName] ? combos[cleanName].avoidAdjacentDuplicate !== false : true);
        combos[cleanName] = {
            presets: _normalizeComboPresetList(presets),
            avoidAdjacentDuplicate: avoidAdjacent,
            updatedAt: new Date().toISOString(),
        };
        saveSubtitlePresetCombos(combos);
        setActiveSubtitlePresetCombo(cleanName);
        return { ok: true, name: cleanName, combo: combos[cleanName], combos };
    }

    function renameSubtitlePresetCombo(oldName, newName) {
        const from = String(oldName || '').trim();
        const to = String(newName || '').trim();
        if (!from || !to) return { ok: false, error: '组合名称不能为空' };
        const combos = loadSubtitlePresetCombos();
        if (!Object.prototype.hasOwnProperty.call(combos, from)) {
            return { ok: false, error: '原组合不存在' };
        }
        if (from === to) return { ok: true, name: to, combos };
        if (Object.prototype.hasOwnProperty.call(combos, to)) {
            return { ok: false, error: `组合「${to}」已存在` };
        }
        const nextCombos = {};
        for (const [k, v] of Object.entries(combos)) {
            if (k === from) {
                nextCombos[to] = { ...v, updatedAt: new Date().toISOString() };
            } else {
                nextCombos[k] = v;
            }
        }
        saveSubtitlePresetCombos(nextCombos);
        if (getActiveSubtitlePresetCombo(combos) === from) {
            setActiveSubtitlePresetCombo(to);
        }
        return { ok: true, name: to, combos: nextCombos };
    }

    function deleteSubtitlePresetCombo(name) {
        const clean = String(name || '').trim();
        const combos = loadSubtitlePresetCombos();
        if (!Object.prototype.hasOwnProperty.call(combos, clean)) {
            return { ok: false, error: '组合不存在' };
        }
        const wasActive = (function () {
            try { return String(localStorage.getItem(SUBTITLE_ACTIVE_COMBO_STORAGE_KEY) || '').trim() === clean; } catch (_) { return false; }
        })();
        delete combos[clean];
        saveSubtitlePresetCombos(combos);
        const remaining = Object.keys(combos);
        const nextActive = wasActive ? (remaining[0] || '') : getActiveSubtitlePresetCombo(combos);
        setActiveSubtitlePresetCombo(nextActive);
        return { ok: true, deleted: clean, activeCombo: nextActive, combos };
    }

    function _isElementVisibleChain(el) {
        if (!el) return false;
        let cur = el;
        while (cur && cur.nodeType === 1) {
            if (typeof window.getComputedStyle === 'function') {
                const cs = window.getComputedStyle(cur);
                if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) return false;
            } else if (cur.style && (cur.style.display === 'none' || cur.style.visibility === 'hidden')) {
                return false;
            }
            if (cur.hidden) return false;
            if (cur === document.body) break;
            cur = cur.parentElement;
        }
        return true;
    }

    function _normalizeValidTaskIndices(rawIndices, totalTasks) {
        const seen = new Set();
        const out = [];
        for (const v of (Array.isArray(rawIndices) ? rawIndices : Array.from(rawIndices || []))) {
            const idx = parseInt(v, 10);
            if (!Number.isFinite(idx) || idx < 0 || idx >= totalTasks || seen.has(idx)) continue;
            seen.add(idx);
            out.push(idx);
        }
        out.sort((a, b) => a - b);
        return out;
    }

    /**
     * 读取当前勾选来源说明与任务下标（严格不兜底成全部任务或 selectedIdx）：
     * - 批量表格可见打开时：优先读取表格首列行勾选框
     * - 主工作台（批量表格未打开）时：优先读取 VideoKit 左侧「任务列表」的导出勾选字段 `_exportSelected`
     */
    function _resolveCheckedReelsTaskState() {
        const tasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
        const total = tasks.length;
        if (total === 0) return { indices: [], sourceLabel: '左侧任务列表' };

        // Path A: 批量表格当前处于可见打开状态
        const rbtTable = document.getElementById('rbt-table');
        if (rbtTable && _isElementVisibleChain(rbtTable)) {
            const rows = rbtTable.querySelectorAll('tbody tr.rbt-row');
            let sawRowCheckbox = false;
            const checkedInTable = [];
            rows.forEach((tr) => {
                const cb = tr.querySelector('.rbt-row-check, .rbt-row-cb, .rbt-select-row, td:first-child input[type="checkbox"]');
                if (!cb) return;
                sawRowCheckbox = true;
                if (cb.checked) {
                    const idx = parseInt(tr.dataset.idx, 10);
                    if (Number.isFinite(idx)) checkedInTable.push(idx);
                }
            });
            if (sawRowCheckbox) {
                return { indices: _normalizeValidTaskIndices(checkedInTable, total), sourceLabel: '批量表格' };
            }
            if (window._batchTableState?.selectedRows) {
                return { indices: _normalizeValidTaskIndices(window._batchTableState.selectedRows, total), sourceLabel: '批量表格' };
            }
            try {
                const getter = (typeof window._getSelectedIndices === 'function')
                    ? window._getSelectedIndices
                    : ((typeof _getSelectedIndices === 'function') ? _getSelectedIndices : null);
                if (getter) {
                    return { indices: _normalizeValidTaskIndices(getter(), total), sourceLabel: '批量表格' };
                }
            } catch (_) {}
        }

        // Path B1: 主工作台优先读取 VideoKit 左侧「任务列表」真实导出勾选状态 (_exportSelected)
        const hasExportFlags = tasks.some(t => t && typeof t._exportSelected === 'boolean');
        if (hasExportFlags) {
            const exportChecked = [];
            for (let i = 0; i < total; i++) {
                if (tasks[i] && tasks[i]._exportSelected === true) {
                    exportChecked.push(i);
                }
            }
            return { indices: _normalizeValidTaskIndices(exportChecked, total), sourceLabel: '左侧任务列表' };
        }

        // Path B2: 兼容无 _exportSelected 字段的旧版/测试场景，依次读取 _getSelectedIndices 与 DOM
        try {
            const getter = (typeof window._getSelectedIndices === 'function')
                ? window._getSelectedIndices
                : ((typeof _getSelectedIndices === 'function') ? _getSelectedIndices : null);
            if (getter) {
                return { indices: _normalizeValidTaskIndices(getter(), total), sourceLabel: '批量表格' };
            }
        } catch (_) {}

        // 兜底 1: 扫描任务列表 DOM 勾选框（仅匹配任务行，排除分组全选框）
        const taskListEl = document.getElementById('reels-task-list') || document.querySelector('.reels-task-list');
        if (taskListEl) {
            const cbs = taskListEl.querySelectorAll('.reels-task-item input[type="checkbox"], [data-idx] input[type="checkbox"]');
            if (cbs && cbs.length > 0) {
                const domChecked = [];
                cbs.forEach((cb, pos) => {
                    if (!cb.checked) return;
                    const holder = cb.closest('[data-idx], [data-task-idx], [data-index]');
                    const rawIdx = holder
                        ? (holder.dataset.idx ?? holder.dataset.taskIdx ?? holder.dataset.index)
                        : (cb.dataset.idx ?? pos);
                    const idx = parseInt(rawIdx, 10);
                    if (Number.isFinite(idx)) domChecked.push(idx);
                });
                return { indices: _normalizeValidTaskIndices(domChecked, total), sourceLabel: '左侧任务列表' };
            }
        }

        // 兜底 2: _batchTableState.selectedRows
        if (window._batchTableState?.selectedRows) {
            return { indices: _normalizeValidTaskIndices(window._batchTableState.selectedRows, total), sourceLabel: '批量表格' };
        }

        // 兜底 3: task 对象自身勾选标记
        const flagged = [];
        for (let i = 0; i < total; i++) {
            const t = tasks[i];
            if (t && (t.checked === true || t._checked === true || t.selected === true)) {
                flagged.push(i);
            }
        }
        return { indices: _normalizeValidTaskIndices(flagged, total), sourceLabel: '左侧任务列表' };
    }

    function getCheckedReelsTaskIndices() {
        return _resolveCheckedReelsTaskState().indices;
    }

    function getCheckedReelsTaskSource() {
        return _resolveCheckedReelsTaskState().sourceLabel;
    }

    /**
     * 仅将选定组合中的字幕样式平均随机分配到「已勾选任务」，
     * 绝不修改未勾选任务，也不修改 overlays / _overlayPresetName / segments / duration。
     */
    function applyRandomSubtitleComboToCheckedTasks(comboNameOrSpec, options = {}) {
        try {
            if (typeof window._applyBatchTableChanges === 'function') {
                window._applyBatchTableChanges();
            }
        } catch (_) {}

        const state = window._reelsState;
        const tasks = Array.isArray(state?.tasks) ? state.tasks : [];
        const checkedIndices = getCheckedReelsTaskIndices();
        if (checkedIndices.length === 0) {
            return {
                ok: false,
                reason: 'no_checked_tasks',
                updatedCount: 0,
                totalTasks: tasks.length,
                uncheckedCount: tasks.length,
                assignments: [],
                distribution: {},
                missingPresets: [],
            };
        }

        let requestedPresets = [];
        let avoidAdjacentDuplicate = true;
        let resolvedComboName = '';

        if (typeof comboNameOrSpec === 'string') {
            resolvedComboName = comboNameOrSpec.trim();
            const combos = loadSubtitlePresetCombos();
            const combo = combos[resolvedComboName];
            if (!combo) {
                return {
                    ok: false,
                    reason: 'combo_not_found',
                    updatedCount: 0,
                    totalTasks: tasks.length,
                    uncheckedCount: tasks.length - checkedIndices.length,
                    assignments: [],
                    distribution: {},
                    missingPresets: [],
                };
            }
            requestedPresets = _normalizeComboPresetList(combo.presets);
            avoidAdjacentDuplicate = combo.avoidAdjacentDuplicate !== false;
        } else if (Array.isArray(comboNameOrSpec)) {
            requestedPresets = _normalizeComboPresetList(comboNameOrSpec);
        } else if (comboNameOrSpec && typeof comboNameOrSpec === 'object') {
            resolvedComboName = String(comboNameOrSpec.name || '').trim();
            requestedPresets = _normalizeComboPresetList(comboNameOrSpec.presets);
            if (typeof comboNameOrSpec.avoidAdjacentDuplicate === 'boolean') {
                avoidAdjacentDuplicate = comboNameOrSpec.avoidAdjacentDuplicate;
            }
        }
        if (options && typeof options.avoidAdjacentDuplicate === 'boolean') {
            avoidAdjacentDuplicate = options.avoidAdjacentDuplicate;
        }

        const available = getAllSubtitlePresetNames();
        const availableSet = new Set(available);
        const validPresets = [];
        const missingPresets = [];
        for (const pName of requestedPresets) {
            if (availableSet.has(pName)) validPresets.push(pName);
            else missingPresets.push(pName);
        }

        if (validPresets.length === 0) {
            return {
                ok: false,
                reason: 'no_valid_presets',
                updatedCount: 0,
                totalTasks: tasks.length,
                uncheckedCount: tasks.length - checkedIndices.length,
                assignments: [],
                distribution: {},
                missingPresets,
            };
        }

        const assigned = buildBalancedRandomSubtitleAssignments(validPresets, checkedIndices.length, {
            avoidAdjacentDuplicate,
            rng: options && options.rng,
        });

        const assignments = [];
        const distribution = {};
        let updatedCount = 0;
        const checkedSet = new Set(checkedIndices);

        for (let i = 0; i < checkedIndices.length; i++) {
            const taskIdx = checkedIndices[i];
            const presetName = assigned[i];
            const task = tasks[taskIdx];
            if (!task || !presetName) continue;

            if (applySubtitlePresetToTaskRow(taskIdx, presetName)) {
                const finalPreset = String(task._subtitlePreset || presetName);
                if (typeof window._applySubtitlePresetToTask === 'function') {
                    try { window._applySubtitlePresetToTask(task, finalPreset); } catch (_) {}
                }
                distribution[finalPreset] = (distribution[finalPreset] || 0) + 1;
                assignments.push({
                    taskIndex: taskIdx,
                    taskId: String(task.id || ''),
                    fileName: String(task.fileName || task.baseName || `任务_${taskIdx + 1}`),
                    presetName: finalPreset,
                });
                updatedCount++;
            }
        }

        if (updatedCount > 0) {
            try {
                const selIdx = state?.selectedIdx ?? -1;
                if (selIdx >= 0 && selIdx < tasks.length && checkedSet.has(selIdx)) {
                    syncSelectedTaskSubtitlePresetUI(tasks[selIdx]);
                }
                if (typeof _renderTaskList === 'function') _renderTaskList();
                else if (typeof window._renderTaskList === 'function') window._renderTaskList();
                if (typeof _renderBatchTable === 'function') _renderBatchTable();
                else if (typeof window._renderBatchTable === 'function') window._renderBatchTable();
                if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.render === 'function') {
                    window.ReelsPreviewV2.render();
                }
                if (typeof window.reelsUpdatePreview === 'function') window.reelsUpdatePreview(true);
                if (typeof window.reelsSaveHistory === 'function') window.reelsSaveHistory();
                if (typeof _batchAutoSave === 'function') _batchAutoSave({ skipSync: true });
                else if (typeof window._batchAutoSave === 'function') window._batchAutoSave({ skipSync: true });
                if (typeof window.__flowcueBackupStorageNow === 'function') window.__flowcueBackupStorageNow();
            } catch (err) {
                console.warn('[FlowCue] post applyRandomSubtitleComboToCheckedTasks refresh warning:', err);
            }
        }

        return {
            ok: true,
            comboName: resolvedComboName,
            updatedCount,
            totalTasks: tasks.length,
            uncheckedCount: Math.max(0, tasks.length - updatedCount),
            assignments,
            distribution,
            missingPresets,
        };
    }

    function _extractPresetSwatchStyle(styleObj) {
        const s = (styleObj && typeof styleObj === 'object') ? styleObj : {};
        const textColor = String(s.color || s.textColor || s.fillColor || s.fontColor || '#f8fafc').trim() || '#f8fafc';
        const strokeColor = String(s.strokeColor || s.outlineColor || s.borderColor || '#000000').trim() || '#000000';
        const rawBg = String(s.backgroundColor || s.bgColor || s.boxColor || '').trim();
        const bgColor = (rawBg && rawBg !== 'transparent' && rawBg !== 'none') ? rawBg : 'rgba(15,23,42,0.88)';
        const textShadow = `-1px -1px 0 ${strokeColor}, 1px -1px 0 ${strokeColor}, -1px 1px 0 ${strokeColor}, 1px 1px 0 ${strokeColor}`;
        return { textColor, bgColor, textShadow };
    }

    function openRandomSubtitleAssignModal() {
        try {
            if (typeof window._applyBatchTableChanges === 'function') {
                window._applyBatchTableChanges();
            }
        } catch (_) {}

        const existing = document.getElementById('flowcue-random-subtitle-modal');
        if (existing) existing.remove();

        const overlay = document.createElement('div');
        overlay.id = 'flowcue-random-subtitle-modal';
        overlay.style.cssText = 'position:fixed;inset:0;z-index:100025;background:rgba(0,0,0,0.74);backdrop-filter:blur(4px);display:flex;align-items:center;justify-content:center;padding:18px;';

        const modal = document.createElement('div');
        modal.style.cssText = 'width:860px;max-width:95vw;max-height:88vh;background:#16192b;border:1px solid rgba(167,139,250,0.52);border-radius:12px;box-shadow:0 22px 64px rgba(0,0,0,0.78);display:flex;flex-direction:column;color:#e2e8f0;font-family:"Microsoft YaHei",system-ui,sans-serif;overflow:hidden;';

        modal.innerHTML = `
            <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;padding:13px 18px;background:linear-gradient(90deg,rgba(124,58,237,0.34),rgba(30,41,59,0.72));border-bottom:1px solid rgba(255,255,255,0.1);">
                <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                    <span style="font-size:15px;font-weight:800;color:#ede9fe;">🎲 字幕样式组合 · 平均随机分配</span>
                    <span id="fc-rsub-checked-pill" style="font-size:12px;font-weight:700;padding:3px 10px;border-radius:12px;"></span>
                </div>
                <button type="button" id="fc-rsub-close-top" style="background:none;border:none;color:#94a3b8;font-size:18px;cursor:pointer;padding:2px 6px;">✕</button>
            </div>
            <div style="display:flex;flex:1;min-height:0;overflow:hidden;">
                <div style="width:240px;flex-shrink:0;border-right:1px solid rgba(255,255,255,0.09);background:rgba(15,23,42,0.55);display:flex;flex-direction:column;min-height:0;padding:12px;gap:10px;">
                    <div style="font-size:12px;font-weight:700;color:#c4b5fd;">📁 我的样式组合</div>
                    <div style="display:flex;gap:6px;">
                        <input type="text" id="fc-rsub-new-name" placeholder="输入组合名称，如：常用爆款" style="flex:1;min-width:0;height:28px;padding:0 8px;border-radius:6px;border:1px solid #475569;background:#0f172a;color:#f8fafc;font-size:12px;box-sizing:border-box;" />
                        <button type="button" id="fc-rsub-create-btn" style="height:28px;padding:0 9px;border-radius:6px;border:none;background:#7c3aed;color:#fff;font-size:12px;font-weight:700;cursor:pointer;flex-shrink:0;">➕ 新建</button>
                    </div>
                    <div id="fc-rsub-create-hint" style="font-size:11px;color:#fda4af;min-height:0;display:none;"></div>
                    <div id="fc-rsub-combo-list" style="flex:1;min-height:0;overflow-y:auto;display:flex;flex-direction:column;gap:6px;padding-right:2px;"></div>
                </div>
                <div style="flex:1;min-width:0;display:flex;flex-direction:column;min-height:0;padding:12px 16px;gap:10px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                        <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                            <span id="fc-rsub-active-title" style="font-size:14px;font-weight:800;color:#f8fafc;"></span>
                            <span id="fc-rsub-selected-count" style="font-size:11px;font-weight:700;padding:2px 8px;border-radius:10px;background:rgba(124,58,237,0.28);color:#ddd6fe;"></span>
                        </div>
                        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                            <input type="text" id="fc-rsub-search" placeholder="搜索字幕样式..." style="width:140px;height:26px;padding:0 8px;border-radius:5px;border:1px solid #334155;background:#0f172a;color:#f8fafc;font-size:11px;box-sizing:border-box;" />
                            <label style="display:inline-flex;align-items:center;gap:4px;font-size:11px;color:#cbd5e1;cursor:pointer;user-select:none;">
                                <input type="checkbox" id="fc-rsub-only-checked" style="accent-color:#7c3aed;cursor:pointer;" />
                                <span>仅看已选</span>
                            </label>
                            <button type="button" id="fc-rsub-sel-all" style="height:26px;padding:0 7px;border-radius:5px;border:1px solid #475569;background:#1e293b;color:#e2e8f0;font-size:11px;cursor:pointer;">全选当前</button>
                            <button type="button" id="fc-rsub-sel-inv" style="height:26px;padding:0 7px;border-radius:5px;border:1px solid #475569;background:#1e293b;color:#e2e8f0;font-size:11px;cursor:pointer;">反选</button>
                            <button type="button" id="fc-rsub-sel-clear" style="height:26px;padding:0 7px;border-radius:5px;border:1px solid #475569;background:#1e293b;color:#fca5a5;font-size:11px;cursor:pointer;">清空</button>
                        </div>
                    </div>
                    <div id="fc-rsub-missing-banner" style="display:none;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border-radius:6px;background:rgba(245,158,11,0.16);border:1px solid rgba(245,158,11,0.45);font-size:11px;color:#fde68a;"></div>
                    <div id="fc-rsub-preset-grid" style="flex:1;min-height:180px;overflow-y:auto;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;align-content:start;padding:4px 2px;"></div>
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:9px 11px;border-radius:8px;background:rgba(15,23,42,0.72);border:1px solid rgba(255,255,255,0.08);font-size:12px;">
                        <div id="fc-rsub-preview-text" style="color:#cbd5e1;flex:1;min-width:200px;"></div>
                        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;color:#ddd6fe;font-weight:600;user-select:none;flex-shrink:0;">
                            <input type="checkbox" id="fc-rsub-avoid-adj" checked style="accent-color:#7c3aed;cursor:pointer;" />
                            <span>尽量避免相邻勾选任务样式重复</span>
                        </label>
                    </div>
                </div>
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:12px 18px;background:#0f172a;border-top:1px solid rgba(255,255,255,0.08);flex-wrap:wrap;">
                <div id="fc-rsub-result-summary" style="font-size:11px;color:#94a3b8;flex:1;min-width:200px;">💡 仅修改勾选任务的「动态字幕模版」，不会改动覆层卡片、电话卡、SRT 字幕或未勾选任务。</div>
                <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
                    <button type="button" id="fc-rsub-apply-btn" style="padding:8px 16px;border-radius:7px;border:none;background:linear-gradient(135deg,#7c3aed,#6d28d9);color:#fff;font-weight:800;font-size:12px;cursor:pointer;">🎲 平均随机分配到已勾选任务</button>
                    <button type="button" id="fc-rsub-close-btn" style="padding:8px 16px;border-radius:7px;border:1px solid #475569;background:#1e293b;color:#cbd5e1;font-size:12px;cursor:pointer;">关闭</button>
                </div>
            </div>
        `;

        overlay.appendChild(modal);
        document.body.appendChild(overlay);

        const checkedPill = modal.querySelector('#fc-rsub-checked-pill');
        const newNameInput = modal.querySelector('#fc-rsub-new-name');
        const createBtn = modal.querySelector('#fc-rsub-create-btn');
        const createHint = modal.querySelector('#fc-rsub-create-hint');
        const comboListEl = modal.querySelector('#fc-rsub-combo-list');
        const activeTitleEl = modal.querySelector('#fc-rsub-active-title');
        const selectedCountEl = modal.querySelector('#fc-rsub-selected-count');
        const searchInput = modal.querySelector('#fc-rsub-search');
        const onlyCheckedCb = modal.querySelector('#fc-rsub-only-checked');
        const selAllBtn = modal.querySelector('#fc-rsub-sel-all');
        const selInvBtn = modal.querySelector('#fc-rsub-sel-inv');
        const selClearBtn = modal.querySelector('#fc-rsub-sel-clear');
        const missingBannerEl = modal.querySelector('#fc-rsub-missing-banner');
        const presetGridEl = modal.querySelector('#fc-rsub-preset-grid');
        const previewTextEl = modal.querySelector('#fc-rsub-preview-text');
        const avoidAdjCb = modal.querySelector('#fc-rsub-avoid-adj');
        const resultSummaryEl = modal.querySelector('#fc-rsub-result-summary');
        const applyBtn = modal.querySelector('#fc-rsub-apply-btn');

        const allAvailablePresets = getAllSubtitlePresetNames();
        const availableSet = new Set(allAvailablePresets);
        const swatchCache = new Map();
        const getSwatch = (presetName) => {
            if (swatchCache.has(presetName)) return swatchCache.get(presetName);
            const sw = _extractPresetSwatchStyle(resolveSubtitlePresetStyleObject(presetName));
            swatchCache.set(presetName, sw);
            return sw;
        };

        let combos = loadSubtitlePresetCombos();
        let activeComboName = getActiveSubtitlePresetCombo(combos);
        let editingComboName = '';
        let pendingDeleteName = '';
        let pendingDeleteTimer = null;

        const showCreateHint = (msg) => {
            if (!createHint) return;
            if (!msg) {
                createHint.style.display = 'none';
                createHint.textContent = '';
            } else {
                createHint.style.display = 'block';
                createHint.textContent = msg;
            }
        };

        const getCurrentComboObj = () => (activeComboName && combos[activeComboName]) ? combos[activeComboName] : null;
        const getValidAndMissing = (comboObj) => {
            const rawList = comboObj ? _normalizeComboPresetList(comboObj.presets) : [];
            const valid = [];
            const missing = [];
            for (const p of rawList) {
                if (availableSet.has(p)) valid.push(p);
                else missing.push(p);
            }
            return { valid, missing };
        };

        const refreshCheckedStatusAndFooter = () => {
            const totalTasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks.length : 0;
            const checkedState = _resolveCheckedReelsTaskState();
            const checkedIndices = checkedState.indices;
            const sourceLabel = checkedState.sourceLabel;
            const checkedCount = checkedIndices.length;
            const comboObj = getCurrentComboObj();
            const { valid } = getValidAndMissing(comboObj);
            const K = valid.length;

            if (checkedPill) {
                if (checkedCount > 0) {
                    checkedPill.textContent = `✅ 已勾选 ${checkedCount} / ${totalTasks} 个任务（${sourceLabel} · 仅分配勾选任务）`;
                    checkedPill.style.background = 'rgba(16,185,129,0.22)';
                    checkedPill.style.border = '1px solid rgba(16,185,129,0.5)';
                    checkedPill.style.color = '#6ee7b7';
                } else {
                    checkedPill.textContent = `⚠️ 当前未勾选任务 (0 / ${totalTasks})（${sourceLabel}）— 不勾选不分配`;
                    checkedPill.style.background = 'rgba(245,158,11,0.2)';
                    checkedPill.style.border = '1px solid rgba(245,158,11,0.5)';
                    checkedPill.style.color = '#fde68a';
                }
            }

            if (previewTextEl) {
                if (!comboObj) {
                    previewTextEl.textContent = '请先在左侧输入名称并创建一个字幕样式组合（可选 7 / 8 / 9 / 10+ 个常用样式）。';
                } else if (K === 0) {
                    previewTextEl.textContent = '请在上方勾选至少 1 个字幕样式加入当前组合。';
                } else if (checkedCount === 0) {
                    previewTextEl.textContent = `组合已选 ${K} 个有效样式；当前未勾选任何任务（不勾选不分配，请先在批量Reels列表勾选任务）。`;
                } else {
                    const lo = Math.floor(checkedCount / K);
                    const hi = Math.ceil(checkedCount / K);
                    const unchecked = Math.max(0, totalTasks - checkedCount);
                    const distDesc = lo === hi
                        ? `每个样式正好分配 ${lo} 条`
                        : `每个样式分配 ${lo}～${hi} 条（最大差值 ≤ 1）`;
                    const extra = checkedCount <= K ? '，且本次零重复' : '';
                    previewTextEl.textContent = `预览：${K} 个样式 → ${checkedCount} 条已勾选任务，${distDesc}${extra}；其余 ${unchecked} 个未勾选任务保持不变。`;
                }
            }

            if (applyBtn) {
                const canApply = Boolean(comboObj && K > 0 && checkedCount > 0);
                applyBtn.disabled = !canApply;
                applyBtn.textContent = checkedCount > 0
                    ? `🎲 平均随机分配到已勾选任务 (${checkedCount} 条)`
                    : '🎲 平均随机分配到已勾选任务 (0 条)';
                applyBtn.style.opacity = canApply ? '1' : '0.45';
                applyBtn.style.cursor = canApply ? 'pointer' : 'not-allowed';
            }
        };

        const renderComboList = () => {
            if (!comboListEl) return;
            comboListEl.replaceChildren();
            const names = Object.keys(combos);
            if (names.length === 0) {
                const empty = document.createElement('div');
                empty.style.cssText = 'padding:14px 10px;border:1px dashed rgba(255,255,255,0.16);border-radius:8px;font-size:11px;color:#94a3b8;text-align:center;line-height:1.6;';
                empty.textContent = '暂无组合。在上方输入组合名并点击「➕ 新建」即可保存常用字幕样式组合。';
                comboListEl.appendChild(empty);
                return;
            }

            for (const name of names) {
                const comboObj = combos[name];
                const { valid } = getValidAndMissing(comboObj);
                const isActive = name === activeComboName;

                const row = document.createElement('div');
                row.style.cssText = `display:flex;align-items:center;gap:6px;padding:7px 8px;border-radius:7px;cursor:pointer;border:1px solid ${isActive ? 'rgba(167,139,250,0.75)' : 'rgba(255,255,255,0.08)'};background:${isActive ? 'rgba(124,58,237,0.28)' : 'rgba(30,41,59,0.55)'};`;

                if (editingComboName === name) {
                    const inp = document.createElement('input');
                    inp.type = 'text';
                    inp.value = name;
                    inp.style.cssText = 'flex:1;min-width:0;height:24px;padding:0 6px;border-radius:4px;border:1px solid #a78bfa;background:#0f172a;color:#fff;font-size:12px;';
                    let finished = false;
                    const commitRename = () => {
                        if (finished) return;
                        finished = true;
                        const nextName = inp.value.trim();
                        editingComboName = '';
                        if (nextName && nextName !== name) {
                            const res = renameSubtitlePresetCombo(name, nextName);
                            if (res.ok) {
                                combos = res.combos;
                                activeComboName = res.name;
                                showCreateHint('');
                            } else {
                                showCreateHint(res.error || '重命名失败');
                            }
                        }
                        renderAll();
                    };
                    inp.addEventListener('keydown', (ev) => {
                        if (ev.key === 'Enter') { ev.preventDefault(); commitRename(); }
                        else if (ev.key === 'Escape') { ev.preventDefault(); finished = true; editingComboName = ''; renderAll(); }
                    });
                    inp.addEventListener('blur', commitRename);
                    row.appendChild(inp);
                    comboListEl.appendChild(row);
                    setTimeout(() => { try { inp.focus(); inp.select(); } catch (_) {} }, 0);
                    continue;
                }

                const titleSpan = document.createElement('span');
                titleSpan.textContent = name;
                titleSpan.title = name;
                titleSpan.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;font-weight:700;color:' + (isActive ? '#f5f3ff' : '#cbd5e1') + ';';

                const cntBadge = document.createElement('span');
                cntBadge.textContent = `${valid.length} 个`;
                cntBadge.style.cssText = 'font-size:10px;font-weight:700;padding:1px 6px;border-radius:8px;background:rgba(15,23,42,0.7);color:#c4b5fd;flex-shrink:0;';

                const renBtn = document.createElement('button');
                renBtn.type = 'button';
                renBtn.textContent = '✏️';
                renBtn.title = '重命名组合';
                renBtn.style.cssText = 'background:none;border:none;color:#cbd5e1;font-size:11px;cursor:pointer;padding:1px 3px;flex-shrink:0;';
                renBtn.addEventListener('click', (ev) => {
                    ev.stopPropagation();
                    editingComboName = name;
                    pendingDeleteName = '';
                    renderComboList();
                });

                const isPendingDel = pendingDeleteName === name;
                const delBtn = document.createElement('button');
                delBtn.type = 'button';
                delBtn.textContent = isPendingDel ? '确认删?' : '🗑️';
                delBtn.title = isPendingDel ? '再次点击确认删除此组合' : '删除此组合';
                delBtn.style.cssText = isPendingDel
                    ? 'background:#dc2626;border:none;border-radius:4px;color:#fff;font-size:10px;font-weight:700;cursor:pointer;padding:2px 5px;flex-shrink:0;'
                    : 'background:none;border:none;color:#fca5a5;font-size:11px;cursor:pointer;padding:1px 3px;flex-shrink:0;';
                delBtn.addEventListener('click', (ev) => {
                    ev.stopPropagation();
                    if (pendingDeleteName === name) {
                        if (pendingDeleteTimer) { clearTimeout(pendingDeleteTimer); pendingDeleteTimer = null; }
                        pendingDeleteName = '';
                        const res = deleteSubtitlePresetCombo(name);
                        if (res.ok) {
                            combos = res.combos;
                            activeComboName = res.activeCombo;
                        }
                        renderAll();
                    } else {
                        pendingDeleteName = name;
                        if (pendingDeleteTimer) clearTimeout(pendingDeleteTimer);
                        pendingDeleteTimer = setTimeout(() => {
                            pendingDeleteName = '';
                            if (overlay.isConnected) renderComboList();
                        }, 3000);
                        renderComboList();
                    }
                });

                row.addEventListener('click', () => {
                    activeComboName = name;
                    setActiveSubtitlePresetCombo(name);
                    pendingDeleteName = '';
                    showCreateHint('');
                    renderAll();
                });

                row.appendChild(titleSpan);
                row.appendChild(cntBadge);
                row.appendChild(renBtn);
                row.appendChild(delBtn);
                comboListEl.appendChild(row);
            }
        };

        const getVisiblePresetNames = (selectedSet) => {
            const q = String(searchInput?.value || '').trim().toLowerCase();
            const onlySel = Boolean(onlyCheckedCb?.checked);
            return allAvailablePresets.filter((p) => {
                if (onlySel && !selectedSet.has(p)) return false;
                if (q && !p.toLowerCase().includes(q)) return false;
                return true;
            });
        };

        const persistActiveComboPresets = (nextPresets, nextAvoidAdj) => {
            if (!activeComboName || !combos[activeComboName]) return;
            const res = saveSubtitlePresetCombo(activeComboName, nextPresets, {
                avoidAdjacentDuplicate: typeof nextAvoidAdj === 'boolean'
                    ? nextAvoidAdj
                    : (combos[activeComboName].avoidAdjacentDuplicate !== false),
            });
            if (res.ok) combos = res.combos;
        };

        const renderPresetGrid = () => {
            if (!presetGridEl) return;
            presetGridEl.replaceChildren();
            const comboObj = getCurrentComboObj();
            const { valid, missing } = getValidAndMissing(comboObj);
            const selectedSet = new Set(comboObj ? comboObj.presets : []);

            if (activeTitleEl) activeTitleEl.textContent = comboObj ? `组合：${activeComboName}` : '未选择组合';
            if (selectedCountEl) selectedCountEl.textContent = `已选 ${valid.length} 个有效样式`;
            if (avoidAdjCb) {
                avoidAdjCb.disabled = !comboObj;
                avoidAdjCb.checked = comboObj ? (comboObj.avoidAdjacentDuplicate !== false) : true;
            }

            if (missingBannerEl) {
                if (comboObj && missing.length > 0) {
                    missingBannerEl.style.display = 'flex';
                    missingBannerEl.replaceChildren();
                    const msgSpan = document.createElement('span');
                    msgSpan.textContent = `⚠️ 有 ${missing.length} 个已保存样式在当前预设库中找不到：${missing.slice(0, 4).join('、')}${missing.length > 4 ? ' 等' : ''}`;
                    const cleanBtn = document.createElement('button');
                    cleanBtn.type = 'button';
                    cleanBtn.textContent = '清理失效项';
                    cleanBtn.style.cssText = 'padding:3px 8px;border-radius:4px;border:1px solid rgba(245,158,11,0.6);background:rgba(245,158,11,0.22);color:#fef3c7;font-size:11px;font-weight:700;cursor:pointer;flex-shrink:0;';
                    cleanBtn.addEventListener('click', () => {
                        persistActiveComboPresets(valid);
                        renderAll();
                    });
                    missingBannerEl.appendChild(msgSpan);
                    missingBannerEl.appendChild(cleanBtn);
                } else {
                    missingBannerEl.style.display = 'none';
                }
            }

            if (allAvailablePresets.length === 0) {
                const empty = document.createElement('div');
                empty.style.cssText = 'grid-column:1 / -1;padding:28px 16px;text-align:center;color:#94a3b8;font-size:12px;';
                empty.textContent = '当前尚未检测到任何字幕样式预设，请先在右侧「T 字幕 → 全样式预设」中保存预设。';
                presetGridEl.appendChild(empty);
                return;
            }

            const visibleNames = getVisiblePresetNames(selectedSet);
            if (visibleNames.length === 0) {
                const empty = document.createElement('div');
                empty.style.cssText = 'grid-column:1 / -1;padding:24px 16px;text-align:center;color:#94a3b8;font-size:12px;';
                empty.textContent = '没有匹配筛选条件的字幕样式。';
                presetGridEl.appendChild(empty);
                return;
            }

            for (const presetName of visibleNames) {
                const isChecked = selectedSet.has(presetName);
                const sw = getSwatch(presetName);

                const item = document.createElement('label');
                item.style.cssText = `display:flex;align-items:center;gap:8px;padding:7px 9px;border-radius:7px;cursor:${comboObj ? 'pointer' : 'default'};user-select:none;border:1px solid ${isChecked ? 'rgba(167,139,250,0.72)' : 'rgba(255,255,255,0.08)'};background:${isChecked ? 'rgba(124,58,237,0.22)' : 'rgba(30,41,59,0.52)'};opacity:${comboObj ? '1' : '0.6'};`;

                const cb = document.createElement('input');
                cb.type = 'checkbox';
                cb.checked = isChecked;
                cb.disabled = !comboObj;
                cb.style.cssText = 'width:15px;height:15px;accent-color:#7c3aed;cursor:pointer;flex-shrink:0;';

                const swatch = document.createElement('span');
                swatch.textContent = 'Aa';
                swatch.style.cssText = `display:inline-flex;align-items:center;justify-content:center;width:30px;height:22px;border-radius:4px;font-size:12px;font-weight:800;flex-shrink:0;color:${sw.textColor};background:${sw.bgColor};text-shadow:${sw.textShadow};border:1px solid rgba(255,255,255,0.16);`;

                const nameEl = document.createElement('span');
                nameEl.textContent = presetName;
                nameEl.title = presetName;
                nameEl.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;color:' + (isChecked ? '#f8fafc' : '#cbd5e1') + ';';

                cb.addEventListener('change', () => {
                    if (!comboObj) return;
                    const curSet = new Set(comboObj.presets);
                    if (cb.checked) curSet.add(presetName);
                    else curSet.delete(presetName);
                    persistActiveComboPresets(Array.from(curSet));
                    renderAll();
                });

                item.appendChild(cb);
                item.appendChild(swatch);
                item.appendChild(nameEl);
                presetGridEl.appendChild(item);
            }
        };

        const renderAll = () => {
            renderComboList();
            renderPresetGrid();
            refreshCheckedStatusAndFooter();
        };

        const handleCreateCombo = () => {
            const rawName = String(newNameInput?.value || '').trim();
            if (!rawName) {
                showCreateHint('请先输入组合名称');
                try { newNameInput?.focus(); } catch (_) {}
                return;
            }
            if (Object.prototype.hasOwnProperty.call(combos, rawName)) {
                activeComboName = rawName;
                setActiveSubtitlePresetCombo(rawName);
                showCreateHint(`已切换到已有组合「${rawName}」`);
                if (newNameInput) newNameInput.value = '';
                renderAll();
                return;
            }
            const res = saveSubtitlePresetCombo(rawName, [], { avoidAdjacentDuplicate: true });
            if (res.ok) {
                combos = res.combos;
                activeComboName = res.name;
                if (newNameInput) newNameInput.value = '';
                showCreateHint('');
                renderAll();
            } else {
                showCreateHint(res.error || '新建组合失败');
            }
        };

        createBtn?.addEventListener('click', handleCreateCombo);
        newNameInput?.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') {
                ev.preventDefault();
                handleCreateCombo();
            }
        });
        searchInput?.addEventListener('input', renderPresetGrid);
        onlyCheckedCb?.addEventListener('change', renderPresetGrid);

        selAllBtn?.addEventListener('click', () => {
            const comboObj = getCurrentComboObj();
            if (!comboObj) return;
            const curSet = new Set(comboObj.presets);
            getVisiblePresetNames(curSet).forEach(p => curSet.add(p));
            persistActiveComboPresets(Array.from(curSet));
            renderAll();
        });
        selInvBtn?.addEventListener('click', () => {
            const comboObj = getCurrentComboObj();
            if (!comboObj) return;
            const curSet = new Set(comboObj.presets);
            getVisiblePresetNames(curSet).forEach((p) => {
                if (curSet.has(p)) curSet.delete(p);
                else curSet.add(p);
            });
            persistActiveComboPresets(Array.from(curSet));
            renderAll();
        });
        selClearBtn?.addEventListener('click', () => {
            const comboObj = getCurrentComboObj();
            if (!comboObj) return;
            persistActiveComboPresets([]);
            renderAll();
        });
        avoidAdjCb?.addEventListener('change', () => {
            const comboObj = getCurrentComboObj();
            if (!comboObj) return;
            persistActiveComboPresets(comboObj.presets, !!avoidAdjCb.checked);
            refreshCheckedStatusAndFooter();
        });

        applyBtn?.addEventListener('click', () => {
            const comboObj = getCurrentComboObj();
            if (!comboObj) return;
            const res = applyRandomSubtitleComboToCheckedTasks(activeComboName, {
                avoidAdjacentDuplicate: !!avoidAdjCb?.checked,
            });
            if (!res.ok) {
                const errText = res.reason === 'no_checked_tasks'
                    ? '当前未勾选任何任务（不勾选不分配，请先在批量Reels列表勾选任务）。'
                    : (res.reason === 'no_valid_presets' ? '当前组合中没有可用字幕样式，请先勾选样式。' : '分配失败');
                if (resultSummaryEl) {
                    resultSummaryEl.textContent = `⚠️ ${errText}`;
                    resultSummaryEl.style.color = '#fde68a';
                }
                if (typeof showToast === 'function') showToast(errText, 'warning', 2800);
                refreshCheckedStatusAndFooter();
                return;
            }
            const distText = Object.entries(res.distribution || {})
                .map(([k, v]) => `${k}×${v}`)
                .join(' · ');
            const okText = `✅ 已为 ${res.updatedCount} 个已勾选任务平均随机分配（${res.uncheckedCount} 个未勾选未动）：${distText}`;
            if (resultSummaryEl) {
                resultSummaryEl.textContent = okText;
                resultSummaryEl.title = okText;
                resultSummaryEl.style.color = '#6ee7b7';
            }
            if (typeof showToast === 'function') {
                showToast(`🎲 已平均随机分配字幕样式到 ${res.updatedCount} 个已勾选任务！`, 'success', 3200);
            }
            refreshCheckedStatusAndFooter();
        });

        const closeModal = () => {
            if (pendingDeleteTimer) { clearTimeout(pendingDeleteTimer); pendingDeleteTimer = null; }
            overlay.remove();
        };
        modal.querySelector('#fc-rsub-close-top')?.addEventListener('click', closeModal);
        modal.querySelector('#fc-rsub-close-btn')?.addEventListener('click', closeModal);
        overlay.addEventListener('click', (ev) => {
            if (ev.target === overlay) closeModal();
        });

        renderAll();
    }

    window.flowcueOpenRandomSubtitleAssignModal = openRandomSubtitleAssignModal;

    function ensureRandomSubtitleAssignButtons() {
        // 1. 批量表格底部栏按钮（紧邻「批量导出标题与预设」左侧或应用按钮左侧）
        const rbtFooter = document.querySelector('#reels-batch-table-overlay .rbt-footer');
        if (rbtFooter && !document.getElementById('flowcue-rbt-random-subtitle-btn')) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.id = 'flowcue-rbt-random-subtitle-btn';
            btn.className = 'rbt-btn';
            btn.textContent = '🎲 随机字幕';
            btn.title = '创建/管理字幕样式组合，一键平均随机分配到已勾选任务（不勾选不分配，仅修改字幕样式）';
            btn.style.cssText = 'padding:0 12px;height:28px;border-radius:6px;background:rgba(124,58,237,0.3);border:1px solid rgba(167,139,250,0.65);color:#ede9fe;font-size:12px;font-weight:700;cursor:pointer;flex-shrink:0;';
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                openRandomSubtitleAssignModal();
            });
            const exportBtn = rbtFooter.querySelector('#flowcue-rbt-export-titles-presets-btn');
            const applyBtn = rbtFooter.querySelector('#rbt-apply-btn');
            if (exportBtn) {
                rbtFooter.insertBefore(btn, exportBtn);
            } else if (applyBtn) {
                rbtFooter.insertBefore(btn, applyBtn);
            } else {
                rbtFooter.appendChild(btn);
            }
        }

        // 2. 批量Reels 主界面顶部工具栏按钮（紧邻「导出标题与预设」右侧）
        const exportTopBtn = document.getElementById('flowcue-top-export-titles-presets-btn');
        const openTableBtn = document.getElementById('reels-open-batch-table-btn');
        const anchorBtn = exportTopBtn || openTableBtn;
        if (anchorBtn && anchorBtn.parentElement && !document.getElementById('flowcue-top-random-subtitle-btn')) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.id = 'flowcue-top-random-subtitle-btn';
            btn.className = 'btn btn-secondary btn-sm';
            btn.textContent = '🎲 随机字幕';
            btn.title = '打开字幕样式组合，平均随机分配到已勾选任务（不勾选不分配，仅修改字幕样式）';
            btn.style.cssText = 'padding:3px 9px;font-size:11px;font-weight:700;border-radius:5px;background:rgba(124,58,237,0.28);border:1px solid rgba(167,139,250,0.58);color:#ede9fe;cursor:pointer;white-space:nowrap;';
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                openRandomSubtitleAssignModal();
            });
            anchorBtn.insertAdjacentElement('afterend', btn);
        }
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 7. 素材快速审核：仅保留「🗑️ 删除」和「⏸️ 暂缓」按钮（移除合格/勉强）
    //    - 删除：直接删除磁盘上的素材文件，并从审核网格中移除
    //    - 暂缓：在该素材所在目录下创建「暂缓」文件夹并将素材挪进去，从当前网格中移除
    // ═══════════════════════════════════════════════════════════════════════
    function decodeReviewPath(rawOrEncoded) {
        let p = String(rawOrEncoded || '');
        try {
            if (p.includes('%')) p = decodeURIComponent(p);
        } catch (_) {}
        return p;
    }

    function releaseMediaHandlesForPath(filePath) {
        if (!filePath) return;
        const encoded = encodeURIComponent(filePath);
        const card = document.querySelector(`[data-review-card="${encoded}"]`);
        if (card) {
            card.querySelectorAll('video').forEach((v) => {
                try {
                    v.pause();
                    v.removeAttribute('src');
                    v.removeAttribute('data-src');
                    v.load();
                } catch (_) {}
            });
            card.querySelectorAll('img').forEach((img) => {
                try { img.removeAttribute('src'); } catch (_) {}
            });
        }
        const modal = document.getElementById('visual-review-image-modal');
        if (modal) {
            modal.querySelectorAll('img, video').forEach((el) => {
                try { el.removeAttribute('src'); } catch (_) {}
            });
        }
    }

    function removeFileFromVisualReviewState(filePath) {
        if (!filePath || typeof visualReviewState === 'undefined' || !visualReviewState) return;
        const encoded = encodeURIComponent(filePath);
        const card = document.querySelector(`[data-review-card="${encoded}"]`);
        if (card) {
            card.style.transition = 'opacity 0.14s ease, transform 0.14s ease';
            card.style.opacity = '0';
            card.style.transform = 'scale(0.92)';
        }

        let needFullRender = false;
        if (Array.isArray(visualReviewState.suites)) {
            visualReviewState.suites.forEach((suite) => {
                if (!suite || !Array.isArray(suite.groups)) return;
                suite.groups.forEach((group) => {
                    if (!group || !Array.isArray(group.files)) return;
                    const beforeLen = group.files.length;
                    group.files = group.files.filter((f) => f && f.path !== filePath);
                    if (group.files.length !== beforeLen && group.files.length === 0) {
                        needFullRender = true;
                    }
                });
                suite.groups = suite.groups.filter((g) => g && Array.isArray(g.files) && g.files.length > 0);
            });
        }
        if (visualReviewState.statuses && filePath in visualReviewState.statuses) {
            delete visualReviewState.statuses[filePath];
        }
        if (Array.isArray(visualReviewState.newlyAddedPaths)) {
            visualReviewState.newlyAddedPaths = visualReviewState.newlyAddedPaths.filter((p) => p !== filePath);
        }
        if (visualReviewState.activePath === filePath) {
            visualReviewState.activePath = '';
        }
        if (typeof visualReviewPersist === 'function') {
            try { visualReviewPersist(); } catch (_) {}
        }

        setTimeout(() => {
            if (needFullRender && typeof visualReviewRender === 'function') {
                visualReviewRender();
            } else if (card && card.isConnected) {
                const section = card.closest('section[id^="visual-review-group-"]');
                card.remove();
                if (section) {
                    const remaining = section.querySelectorAll('article[data-review-card]').length;
                    const hintEl = section.querySelector('.hint');
                    if (hintEl) hintEl.textContent = `${remaining} 个候选`;
                }
            }
        }, 140);
    }

    async function flowcueVisualReviewDelete(rawOrEncodedPath) {
        const filePath = decodeReviewPath(rawOrEncodedPath);
        if (!filePath) return;
        const fileName = filePath.split(/[\\/]/).pop() || filePath;
        releaseMediaHandlesForPath(filePath);

        try {
            let ok = false;
            let errMsg = '';
            if (CTRL_PORT > 0) {
                const resp = await fetch(`http://127.0.0.1:${CTRL_PORT}/visual-review-delete-file`, {
                    method: 'POST',
                    headers: buildCtrlHeaders(),
                    body: JSON.stringify({ filePath }),
                });
                const data = await resp.json();
                ok = !!(data && data.ok);
                errMsg = data?.error || '';
            } else if (window.electronAPI?.trashFiles) {
                const res = await window.electronAPI.trashFiles([filePath]);
                ok = !!(res && res.success !== false);
                errMsg = res?.error || '';
            }
            if (!ok) {
                if (typeof showToast === 'function') {
                    showToast(`❌ 删除失败: ${errMsg || fileName}`, 'error', 3500);
                }
                return;
            }
            const modal = document.getElementById('visual-review-image-modal');
            if (modal) modal.remove();
            removeFileFromVisualReviewState(filePath);
            if (typeof showToast === 'function') {
                showToast(`🗑️ 已删除素材: ${fileName}`, 'info', 2200);
            }
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(`❌ 删除异常: ${err.message || err}`, 'error', 3500);
            }
        }
    }

    async function flowcueVisualReviewDefer(rawOrEncodedPath) {
        const filePath = decodeReviewPath(rawOrEncodedPath);
        if (!filePath) return;
        const fileName = filePath.split(/[\\/]/).pop() || filePath;
        releaseMediaHandlesForPath(filePath);

        try {
            let ok = false;
            let errMsg = '';
            if (CTRL_PORT > 0) {
                const resp = await fetch(`http://127.0.0.1:${CTRL_PORT}/visual-review-defer-file`, {
                    method: 'POST',
                    headers: buildCtrlHeaders(),
                    body: JSON.stringify({ filePath }),
                });
                const data = await resp.json();
                ok = !!(data && data.ok);
                errMsg = data?.error || '';
            } else if (window.electronAPI?.moveToFolder) {
                const parentDir = filePath.replace(/[\\/][^\\/]+$/, '');
                const sep = filePath.includes('\\') ? '\\' : '/';
                const deferDir = `${parentDir}${sep}暂缓`;
                const res = await window.electronAPI.moveToFolder(filePath, deferDir);
                ok = !!(res && res.success !== false);
                errMsg = res?.error || '';
            }
            if (!ok) {
                if (typeof showToast === 'function') {
                    showToast(`❌ 移入暂缓失败: ${errMsg || fileName}`, 'error', 3500);
                }
                return;
            }
            const modal = document.getElementById('visual-review-image-modal');
            if (modal) modal.remove();
            removeFileFromVisualReviewState(filePath);
            if (typeof showToast === 'function') {
                showToast(`⏸️ 已移入「暂缓」文件夹: ${fileName}`, 'success', 2400);
            }
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(`❌ 移入暂缓异常: ${err.message || err}`, 'error', 3500);
            }
        }
    }

    window.flowcueVisualReviewDelete = flowcueVisualReviewDelete;
    window.flowcueVisualReviewDefer = flowcueVisualReviewDefer;

    function escapeHtmlAttr(raw) {
        return String(raw == null ? '' : raw)
            .replace(/&/g, '&amp;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    function ensureVisualReviewCardStyleAndDelegation() {
        if (!document.getElementById('flowcue-vr-btn-style')) {
            const style = document.createElement('style');
            style.id = 'flowcue-vr-btn-style';
            style.textContent = [
                'button[data-flowcue-vr-btn="delete"][data-flowcue-encoded]{min-height:40px;border:0;border-right:1px solid var(--border-color);cursor:pointer;font-size:13px;font-weight:800;letter-spacing:0.5px;transition:all .15s;background:rgba(185,28,28,0.26);color:#fca5a5;}',
                'button[data-flowcue-vr-btn="delete"][data-flowcue-encoded]:hover{background:linear-gradient(180deg,#dc2626,#b91c1c);color:#fff;}',
                'button[data-flowcue-vr-btn="defer"][data-flowcue-encoded]{min-height:40px;border:0;cursor:pointer;font-size:13px;font-weight:800;letter-spacing:0.5px;transition:all .15s;background:rgba(217,119,6,0.26);color:#fde68a;}',
                'button[data-flowcue-vr-btn="defer"][data-flowcue-encoded]:hover{background:linear-gradient(180deg,#d97706,#b45309);color:#fff;}',
            ].join('');
            (document.head || document.documentElement).appendChild(style);
        }
        if (!window.__flowcueVrDelegatedClickInstalled) {
            window.__flowcueVrDelegatedClickInstalled = true;
            document.addEventListener('click', (e) => {
                const target = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('button[data-flowcue-vr-btn][data-flowcue-encoded]')
                    : null;
                if (!target) return;
                e.stopPropagation();
                const action = target.dataset?.flowcueVrBtn || target.getAttribute?.('data-flowcue-vr-btn') || '';
                const encoded = target.dataset?.flowcueEncoded || target.getAttribute?.('data-flowcue-encoded') || '';
                if (!encoded) return;
                if (action === 'delete') {
                    window.flowcueVisualReviewDelete(encoded);
                } else if (action === 'defer') {
                    window.flowcueVisualReviewDefer(encoded);
                }
            }, true);
        }
    }

    function buildDeleteDeferButtonsHtml(encoded) {
        const safeEnc = escapeHtmlAttr(encoded);
        return (
            `<button type="button" data-flowcue-vr-btn="delete" data-flowcue-encoded="${safeEnc}" title="直接从磁盘删除该素材文件">🗑️ 删除</button>` +
            `<button type="button" data-flowcue-vr-btn="defer" data-flowcue-encoded="${safeEnc}" title="在当前目录下创建「暂缓」文件夹并将素材挪进去">⏸️ 暂缓</button>`
        );
    }

    function mountDeleteDeferButtons(container, encoded, modalMode = false) {
        if (!container) return;
        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.dataset.flowcueVrBtn = 'delete';
        delBtn.textContent = '🗑️ 删除';
        delBtn.title = modalMode ? '直接删除该素材文件' : '直接从磁盘删除该素材文件';
        if (modalMode) {
            delBtn.className = 'btn';
            delBtn.style.cssText = 'background:linear-gradient(180deg,#dc2626,#b91c1c);color:#ffffff;font-weight:800;border-radius:20px;padding:7px 22px;border:1px solid #f87171;cursor:pointer;';
        } else {
            delBtn.style.cssText = 'min-height:40px;border:0;border-right:1px solid var(--border-color);cursor:pointer;font-size:13px;font-weight:800;letter-spacing:0.5px;transition:all .15s;background:rgba(185,28,28,0.26);color:#fca5a5;';
            delBtn.addEventListener('mouseenter', () => {
                delBtn.style.background = 'linear-gradient(180deg,#dc2626,#b91c1c)';
                delBtn.style.color = '#fff';
            });
            delBtn.addEventListener('mouseleave', () => {
                delBtn.style.background = 'rgba(185,28,28,0.26)';
                delBtn.style.color = '#fca5a5';
            });
        }
        delBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            window.flowcueVisualReviewDelete(encoded);
        });

        const deferBtn = document.createElement('button');
        deferBtn.type = 'button';
        deferBtn.dataset.flowcueVrBtn = 'defer';
        deferBtn.textContent = '⏸️ 暂缓';
        deferBtn.title = modalMode ? '移入当前目录下的「暂缓」文件夹' : '在当前目录下创建「暂缓」文件夹并将素材挪进去';
        if (modalMode) {
            deferBtn.className = 'btn';
            deferBtn.style.cssText = 'background:linear-gradient(180deg,#d97706,#b45309);color:#ffffff;font-weight:800;border-radius:20px;padding:7px 22px;border:1px solid #fbbf24;cursor:pointer;';
        } else {
            deferBtn.style.cssText = 'min-height:40px;border:0;cursor:pointer;font-size:13px;font-weight:800;letter-spacing:0.5px;transition:all .15s;background:rgba(217,119,6,0.26);color:#fde68a;';
            deferBtn.addEventListener('mouseenter', () => {
                deferBtn.style.background = 'linear-gradient(180deg,#d97706,#b45309)';
                deferBtn.style.color = '#fff';
            });
            deferBtn.addEventListener('mouseleave', () => {
                deferBtn.style.background = 'rgba(217,119,6,0.26)';
                deferBtn.style.color = '#fde68a';
            });
        }
        deferBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            window.flowcueVisualReviewDefer(encoded);
        });

        container.replaceChildren(delBtn, deferBtn);
    }

    function patchVisualReviewDom() {
        const vrRoot = document.getElementById('media-visual-review') || document.getElementById('mtb-visual-review');
        if (vrRoot) {
            // 1. 替换所有卡片底部的「✓ 合格 / △ 勉强」按钮为「🗑️ 删除 / ⏸️ 暂缓」
            vrRoot.querySelectorAll('article[data-review-card]').forEach((card) => {
                if (card.dataset.flowcueVrPatched === '1') return;
                const passBtn = card.querySelector('[data-review-status="pass"]');
                const btnContainer = passBtn ? passBtn.parentElement : null;
                const encoded = card.getAttribute('data-review-card') || '';
                if (btnContainer && encoded) {
                    mountDeleteDeferButtons(btnContainer, encoded, false);
                    card.dataset.flowcueVrPatched = '1';
                }
            });

            // 2. 隐藏不再需要的「合格/勉强」徽章、筛选项与底部汇总按钮
            vrRoot.querySelectorAll('[data-group-badge], [data-suite-chosen-count], [data-suite-unselected-count]').forEach((el) => {
                el.style.display = 'none';
            });
            vrRoot.querySelectorAll('input[onchange*="NeedsReviewOnly"]').forEach((inp) => {
                const lbl = inp.closest('label');
                if (lbl) lbl.style.display = 'none';
            });
            vrRoot.querySelectorAll('button[onclick*="visualReviewSetView"], button[onclick*="visualReviewCollectSelected"], button[onclick*="visualReviewMoveRejects"], button[onclick*="visualReviewSave"]').forEach((btn) => {
                btn.style.display = 'none';
            });
            vrRoot.querySelectorAll('[data-review-count]').forEach((el) => {
                const span = el.closest('span.hint');
                if (span) span.style.display = 'none';
            });
            vrRoot.querySelectorAll('button').forEach((btn) => {
                if ((btn.textContent || '').includes('当前审核报告')) {
                    btn.style.display = 'none';
                }
            });
        }

        // 3. 替换大图预览弹窗底部的「合格 / 勉强 / 淘汰」按钮为「🗑️ 删除 / ⏸️ 暂缓」
        const imgModal = document.getElementById('visual-review-image-modal');
        if (imgModal && imgModal.dataset.flowcueVrModalPatched !== '1') {
            const passBtn = imgModal.querySelector('#vr-status-pass-btn');
            const bar = passBtn ? passBtn.parentElement : null;
            const folderBtn = imgModal.querySelector('button[onclick*="visualReviewOpenVideoFolder"]');
            const m = folderBtn ? (folderBtn.getAttribute('onclick') || '').match(/'([^']+)'/) : null;
            const encoded = m ? m[1] : '';
            if (bar && encoded) {
                imgModal.dataset.flowcueVrModalPatched = '1';
                mountDeleteDeferButtons(bar, encoded, true);
            }
        }

        // 4. 替换右键菜单中的「快捷标记 (合格/勉强/淘汰)」为「🗑️ 删除 / ⏸️ 暂缓」
        const ctxMenu = document.getElementById('visual-review-context-menu');
        if (ctxMenu && ctxMenu.dataset.flowcueVrMenuPatched !== '1') {
            const passItem = ctxMenu.querySelector('[data-action="status-pass"]');
            if (passItem) {
                ctxMenu.dataset.flowcueVrMenuPatched = '1';
                const usableItem = ctxMenu.querySelector('[data-action="status-usable"]');
                const rejectItem = ctxMenu.querySelector('[data-action="status-reject"]');
                const clearItem = ctxMenu.querySelector('[data-action="status-clear"]');
                if (usableItem) usableItem.remove();
                if (rejectItem) rejectItem.remove();
                if (clearItem) clearItem.remove();

                const activePath = window.visualReviewState?.activePath || '';
                const encoded = encodeURIComponent(activePath);
                const itemStyle = passItem.getAttribute('style') || '';

                const delDiv = document.createElement('div');
                delDiv.className = 'vr-menu-item';
                delDiv.style.cssText = itemStyle + ';color:#f87171;font-weight:700;';
                delDiv.innerHTML = '<span>🗑️</span><span>删除该素材 (直接删除文件)</span>';
                delDiv.addEventListener('click', (e) => {
                    e.stopPropagation();
                    ctxMenu.remove();
                    if (encoded) flowcueVisualReviewDelete(encoded);
                });

                const deferDiv = document.createElement('div');
                deferDiv.className = 'vr-menu-item';
                deferDiv.style.cssText = itemStyle + ';color:#fbbf24;font-weight:700;';
                deferDiv.innerHTML = '<span>⏸️</span><span>暂缓该素材 (移入「暂缓」文件夹)</span>';
                deferDiv.addEventListener('click', (e) => {
                    e.stopPropagation();
                    ctxMenu.remove();
                    if (encoded) flowcueVisualReviewDefer(encoded);
                });

                passItem.replaceWith(delDiv, deferDiv);
            }
        }
    }

    function installVisualReviewHooks() {
        ensureVisualReviewCardStyleAndDelegation();

        // 扫描文件夹时自动排除「暂缓」子文件夹中的素材
        if (typeof window.visualReviewIsSupportedMedia === 'function' && !window.visualReviewIsSupportedMedia._flowcueWrapped) {
            const origSupported = window.visualReviewIsSupportedMedia;
            const wrappedSupported = function (item) {
                const p = String(item?.path || item?.name || '');
                if (/[\\/]暂缓([\\/]|$)/u.test(p)) return false;
                return origSupported.apply(this, arguments);
            };
            wrappedSupported._flowcueWrapped = true;
            window.visualReviewIsSupportedMedia = wrappedSupported;
            try { visualReviewIsSupportedMedia = wrappedSupported; } catch (_) {}
        }

        // 钩住卡片生成函数，直接输出「🗑️ 删除」与「⏸️ 暂缓」按钮
        if (typeof window.visualReviewCard === 'function' && !window.visualReviewCard._flowcueWrapped) {
            const origCard = window.visualReviewCard;
            const wrappedCard = function (file) {
                const html = origCard.apply(this, arguments);
                const encoded = encodeURIComponent(file?.path || '');
                return html.replace(
                    /<div style="display:grid;grid-template-columns:repeat\(2,minmax\(0,1fr\)\);border-top:1px solid var\(--border-color\);">[\s\S]*?<\/div>\s*<\/article>/,
                    `<div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));border-top:1px solid var(--border-color);">${buildDeleteDeferButtonsHtml(encoded)}</div></article>`
                );
            };
            wrappedCard._flowcueWrapped = true;
            window.visualReviewCard = wrappedCard;
            try { visualReviewCard = wrappedCard; } catch (_) {}
        }

        // 钩住 visualReviewRender，渲染完成后立即清理合格/勉强元素
        if (typeof window.visualReviewRender === 'function' && !window.visualReviewRender._flowcueWrapped) {
            const origVrRender = window.visualReviewRender;
            const wrappedVrRender = function () {
                const res = origVrRender.apply(this, arguments);
                try { patchVisualReviewDom(); } catch (_) {}
                return res;
            };
            wrappedVrRender._flowcueWrapped = true;
            window.visualReviewRender = wrappedVrRender;
            try { visualReviewRender = wrappedVrRender; } catch (_) {}
        }

        patchVisualReviewDom();
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 8. 字幕 & 覆层「样式作用域」默认设为「仅当前任务」，并在覆层面板补齐三档作用域切换
    // ═══════════════════════════════════════════════════════════════════════
    const FLOWCUE_SUB_SCOPE_KEY = 'flowcue_subtitle_style_scope';
    const FLOWCUE_OV_SCOPE_KEY = 'flowcue_overlay_style_scope';
    const VALID_STYLE_SCOPES = new Set(['task', 'folder', 'all']);

    function getSavedScopeOrDefault(storageKey) {
        try {
            const raw = localStorage.getItem(storageKey);
            if (raw && VALID_STYLE_SCOPES.has(raw)) return raw;
        } catch (_) {}
        return null;
    }

    function getOverlayStyleScope() {
        const el = document.getElementById('flowcue-overlay-style-scope');
        if (el && VALID_STYLE_SCOPES.has(el.value)) return el.value;
        return getSavedScopeOrDefault(FLOWCUE_OV_SCOPE_KEY) || 'task';
    }

    function getOverlayScopeTargetTasks(panel) {
        if (panel?.videoCanvas?.scopedTask) return [panel.videoCanvas.scopedTask];
        const state = window._reelsState;
        const allTasks = Array.isArray(state?.tasks) ? state.tasks : [];
        const selectedTask = (state && state.selectedIdx >= 0 && state.selectedIdx < allTasks.length)
            ? allTasks[state.selectedIdx]
            : (typeof window._getSelectedTask === 'function' ? window._getSelectedTask() : null);

        const scope = getOverlayStyleScope();
        if (scope === 'all') {
            return allTasks;
        }
        if (scope === 'folder') {
            const groupFromCanvas = panel?.videoCanvas?.getTaskGroupTasks?.();
            if (Array.isArray(groupFromCanvas) && groupFromCanvas.length > 0) return groupFromCanvas;
            if (typeof window._getCurrentReelsGroupTasks === 'function') {
                const groupFromHelper = window._getCurrentReelsGroupTasks();
                if (Array.isArray(groupFromHelper) && groupFromHelper.length > 0) return groupFromHelper;
            }
        }
        return selectedTask ? [selectedTask] : [];
    }

    function syncOverlayApplyAllCheckboxes(panel, scope) {
        const enableGroupSync = scope === 'folder' || scope === 'all';
        const root = panel?.container || document;
        ['#rop-card-apply-all', '#rop-scroll-apply-all'].forEach((sel) => {
            const cb = root.querySelector(sel) || document.querySelector(sel);
            if (cb) {
                cb.checked = enableGroupSync;
                const span = cb.nextElementSibling;
                if (span && span.tagName === 'SPAN') {
                    span.textContent = scope === 'all' ? '应用到全部任务' : (scope === 'folder' ? '应用到当前分组' : '应用到当前任务组');
                }
            }
        });
    }

    function propagateOverlayPresetToScopedTasks(panel, presetName, mode = 'replace') {
        if (!presetName || panel?.videoCanvas?.scopedTask) return;
        const scope = getOverlayStyleScope();
        if (scope !== 'folder' && scope !== 'all') return;
        const state = window._reelsState;
        const allTasks = Array.isArray(state?.tasks) ? state.tasks : [];
        const activeTask = (state && state.selectedIdx >= 0 && state.selectedIdx < allTasks.length) ? allTasks[state.selectedIdx] : null;
        const targets = getOverlayScopeTargetTasks(panel);
        let changed = 0;
        for (const t of targets) {
            if (!t || t === activeTask) continue;
            try {
                if (typeof window._applyAndVerifyOverlayGroupPresetToTask === 'function') {
                    window._applyAndVerifyOverlayGroupPresetToTask(t, presetName, { addScroll: false, clearText: false, mode });
                } else if (typeof window._applyOverlayGroupPresetToTask === 'function') {
                    window._applyOverlayGroupPresetToTask(t, presetName, { addScroll: false, clearText: false, mode });
                } else if (activeTask && Array.isArray(activeTask.overlays)) {
                    t.overlays = JSON.parse(JSON.stringify(activeTask.overlays));
                }
                t._overlayPresetName = presetName;
                changed++;
            } catch (_) {}
        }
        if (changed > 0) {
            try { if (typeof window._renderBatchTable === 'function') window._renderBatchTable(); } catch (_) {}
            try { if (typeof window._batchAutoSave === 'function') window._batchAutoSave(); } catch (_) {}
        }
    }

    let _isPropagatingOverlayScope = false;
    function propagateGenericOverlayStyleToScopedTasks(panel, ov) {
        if (_isPropagatingOverlayScope || !ov || panel?.videoCanvas?.scopedTask) return;
        const scope = getOverlayStyleScope();
        if (scope !== 'folder' && scope !== 'all') return;

        _isPropagatingOverlayScope = true;
        try {
            if (ov.type === 'textcard' && typeof panel?._applyTextcardStyleToAllTasks === 'function') {
                panel._applyTextcardStyleToAllTasks(ov);
                return;
            }
            if (ov.type === 'scroll' && typeof panel?._applyScrollStyleToAllTasks === 'function') {
                panel._applyScrollStyleToAllTasks(ov);
                return;
            }
            const srcMgrOverlays = panel?.videoCanvas?.overlayMgr?.overlays || [];
            const sameTypeIndex = srcMgrOverlays.filter(x => x && x.type === ov.type).indexOf(ov);
            if (sameTypeIndex < 0) return;

            const EXCLUDED_KEYS = new Set([
                'id', 'text', 'title', 'title_text', 'body', 'body_text', 'content',
                'scroll_title', 'scroll_body', 'subtitle_time_slices', 'src', 'path', 'filePath'
            ]);
            const stylePatch = {};
            for (const [k, v] of Object.entries(ov)) {
                if (!EXCLUDED_KEYS.has(k) && v !== undefined) {
                    stylePatch[k] = (v && typeof v === 'object') ? JSON.parse(JSON.stringify(v)) : v;
                }
            }

            const state = window._reelsState;
            const activeTask = (state && state.selectedIdx >= 0) ? state.tasks?.[state.selectedIdx] : null;
            for (const t of getOverlayScopeTargetTasks(panel)) {
                if (!t || t === activeTask || !Array.isArray(t.overlays)) continue;
                const matches = t.overlays.filter(x => x && x.type === ov.type);
                const targetOv = matches[sameTypeIndex];
                if (targetOv && targetOv !== ov) {
                    Object.assign(targetOv, JSON.parse(JSON.stringify(stylePatch)));
                }
            }
        } finally {
            _isPropagatingOverlayScope = false;
        }
    }

    function applySubtitleScopeDefaultUI(forceIfUnset = true) {
        const sel = document.getElementById('reels-style-scope');
        if (!sel) return;
        const saved = getSavedScopeOrDefault(FLOWCUE_SUB_SCOPE_KEY);
        const taskOpt = Array.from(sel.options || []).find(o => o.value === 'task');
        const folderOpt = Array.from(sel.options || []).find(o => o.value === 'folder');
        if (taskOpt) taskOpt.defaultSelected = true;
        if (folderOpt) folderOpt.defaultSelected = false;

        if (saved) {
            if (sel.value !== saved) sel.value = saved;
            if (window._reelsState) window._reelsState.lastSubtitleStyleScope = saved;
        } else if (forceIfUnset && sel.dataset.flowcueDefaultApplied !== '1') {
            sel.dataset.flowcueDefaultApplied = '1';
            sel.value = 'task';
            if (window._reelsState) window._reelsState.lastSubtitleStyleScope = 'task';
            try {
                if (typeof window._resolveSubtitleStyleForTask === 'function' && typeof window._getSelectedTask === 'function' && typeof window._writeStyleToUI === 'function') {
                    const st = window._resolveSubtitleStyleForTask(window._getSelectedTask());
                    if (st) window._writeStyleToUI(st);
                }
            } catch (_) {}
        }

        const hintSpan = sel.parentElement?.querySelector('span');
        if (hintSpan) {
            hintSpan.textContent = '默认：仅当前任务生效（可切换为当前分组或全部任务）';
        }

        if (sel.dataset.flowcueScopeBound !== '1') {
            sel.dataset.flowcueScopeBound = '1';
            sel.addEventListener('change', () => {
                const chosen = VALID_STYLE_SCOPES.has(sel.value) ? sel.value : 'task';
                try { localStorage.setItem(FLOWCUE_SUB_SCOPE_KEY, chosen); } catch (_) {}
                if (window._reelsState) window._reelsState.lastSubtitleStyleScope = chosen;
            });
        }
    }

    function ensureOverlayStyleScopeControl() {
        const presetSelect = document.getElementById('rop-group-preset-select');
        if (!presetSelect) return;
        const groupBox = presetSelect.closest('.rop-group');
        if (!groupBox) return;

        let row = document.getElementById('flowcue-overlay-scope-row');
        if (!row) {
            row = document.createElement('div');
            row.id = 'flowcue-overlay-scope-row';
            row.style.cssText = 'display:flex;align-items:center;gap:6px;margin-top:6px;padding-top:6px;border-top:1px solid var(--border-color);flex-wrap:wrap;';
            row.innerHTML = `
                <label for="flowcue-overlay-style-scope" style="font-size:11px;color:var(--text-secondary);white-space:nowrap;">样式作用域:</label>
                <select id="flowcue-overlay-style-scope" class="rop-select" style="flex:1;min-width:130px;font-size:11px;">
                    <option value="task" selected>仅当前任务</option>
                    <option value="folder">当前分组 / 文件夹队列</option>
                    <option value="all">全部任务</option>
                </select>
                <span id="flowcue-overlay-scope-hint" style="width:100%;font-size:10px;color:var(--text-muted);">默认：仅当前任务生效（不互相串改其他任务覆层）</span>
            `;
            const previewBgRow = Array.from(groupBox.children).find(ch => (ch.textContent || '').includes('仅预览背景'));
            if (previewBgRow) {
                groupBox.insertBefore(row, previewBgRow);
            } else {
                groupBox.appendChild(row);
            }
        }

        const ovSel = document.getElementById('flowcue-overlay-style-scope');
        const ovHint = document.getElementById('flowcue-overlay-scope-hint');
        const updateHint = (v) => {
            if (!ovHint) return;
            if (v === 'all') ovHint.textContent = '同步作用：当前覆层预设/样式调整会应用到全部任务';
            else if (v === 'folder') ovHint.textContent = '同步作用：仅在同一分组或文件夹队列内保持覆层一致';
            else ovHint.textContent = '默认：仅当前任务生效（不互相串改其他任务覆层）';
        };

        if (ovSel) {
            const desired = getSavedScopeOrDefault(FLOWCUE_OV_SCOPE_KEY) || 'task';
            if (ovSel.dataset.flowcueInit !== '1') {
                ovSel.dataset.flowcueInit = '1';
                ovSel.value = desired;
                updateHint(desired);
                syncOverlayApplyAllCheckboxes(window._reelsState?.overlayPanel, desired);
            }
            if (ovSel.dataset.flowcueBound !== '1') {
                ovSel.dataset.flowcueBound = '1';
                ovSel.addEventListener('change', () => {
                    const next = VALID_STYLE_SCOPES.has(ovSel.value) ? ovSel.value : 'task';
                    try { localStorage.setItem(FLOWCUE_OV_SCOPE_KEY, next); } catch (_) {}
                    updateHint(next);
                    const panel = window._reelsState?.overlayPanel;
                    syncOverlayApplyAllCheckboxes(panel, next);
                    if ((next === 'folder' || next === 'all') && panel?._selectedOv) {
                        propagateGenericOverlayStyleToScopedTasks(panel, panel._selectedOv);
                    }
                    try { if (typeof window._batchAutoSave === 'function') window._batchAutoSave(); } catch (_) {}
                });
            }
        }
    }

    function installStyleScopeEnhancements() {
        // 1. 覆写字幕 _getSubtitleStyleScope 默认兜底为 'task'
        if (!window._getSubtitleStyleScope || !window._getSubtitleStyleScope._flowcueScopeWrapped) {
            const flowcueGetSubScope = function () {
                const el = document.getElementById('reels-style-scope');
                return (el && el.value) ? el.value : (getSavedScopeOrDefault(FLOWCUE_SUB_SCOPE_KEY) || 'task');
            };
            flowcueGetSubScope._flowcueScopeWrapped = true;
            window._getSubtitleStyleScope = flowcueGetSubScope;
            try { _getSubtitleStyleScope = flowcueGetSubScope; } catch (_) {}
        }

        // 2. 拦截 applyRestoredProject：恢复工程时若用户从未改过 FlowCue 作用域偏好，则保持默认 'task'
        if (typeof window.applyRestoredProject === 'function' && !window.applyRestoredProject._flowcueScopeWrapped) {
            const origApplyRestored = window.applyRestoredProject;
            const wrappedApplyRestored = function (result) {
                const res = origApplyRestored.apply(this, arguments);
                try {
                    const sel = document.getElementById('reels-style-scope');
                    if (sel) {
                        const saved = getSavedScopeOrDefault(FLOWCUE_SUB_SCOPE_KEY);
                        const finalScope = saved || 'task';
                        sel.value = finalScope;
                        if (window._reelsState) window._reelsState.lastSubtitleStyleScope = finalScope;
                    }
                } catch (_) {}
                return res;
            };
            wrappedApplyRestored._flowcueScopeWrapped = true;
            window.applyRestoredProject = wrappedApplyRestored;
            try { applyRestoredProject = wrappedApplyRestored; } catch (_) {}
        }

        applySubtitleScopeDefaultUI(true);
        ensureOverlayStyleScopeControl();

        // 3. 增强 ReelsOverlayPanel 作用域与预设/属性联动
        const PanelProto = window.ReelsOverlayPanel?.prototype || (window._reelsState?.overlayPanel ? Object.getPrototypeOf(window._reelsState.overlayPanel) : null);
        if (PanelProto && !PanelProto._flowcueOverlayScopePatched) {
            PanelProto._flowcueOverlayScopePatched = true;
            PanelProto._getStyleApplyScopeTasks = function () {
                return getOverlayScopeTargetTasks(this);
            };

            const origLoad = PanelProto._loadOverlayGroupPreset;
            if (typeof origLoad === 'function') {
                PanelProto._loadOverlayGroupPreset = async function (specificMode = null) {
                    const res = await origLoad.call(this, specificMode);
                    const select = this.container?.querySelector('#rop-group-preset-select') || document.querySelector('#rop-group-preset-select');
                    const chosenName = (select && select.value) || this._activePresetName || '';
                    if (chosenName) {
                        propagateOverlayPresetToScopedTasks(this, chosenName, specificMode || 'replace');
                    }
                    return res;
                };
            }

            const origApplyGallery = PanelProto._applyPresetFromGallery;
            if (typeof origApplyGallery === 'function') {
                PanelProto._applyPresetFromGallery = async function (presetData, mode, presetName = '') {
                    const ok = await origApplyGallery.call(this, presetData, mode, presetName);
                    const resolvedName = presetName || presetData?.name || this._activePresetName || '';
                    if (ok && resolvedName) {
                        propagateOverlayPresetToScopedTasks(this, resolvedName, mode || 'replace');
                    }
                    return ok;
                };
            }
        }

        const livePanel = window._reelsState?.overlayPanel;
        if (livePanel && livePanel.videoCanvas && !livePanel.videoCanvas._flowcueScopeOnChangeChained) {
            const prevOnChange = livePanel.videoCanvas.onOverlayChange;
            livePanel.videoCanvas.onOverlayChange = function (ov) {
                if (typeof prevOnChange === 'function') {
                    prevOnChange.call(this, ov);
                }
                try {
                    if (ov) propagateGenericOverlayStyleToScopedTasks(livePanel, ov);
                } catch (_) {}
            };
            livePanel.videoCanvas._flowcueScopeOnChangeChained = true;
        }
    }

    // ═══════════════════════════════════════════════════════════════════════
    // 8. FlowCue 精简纯净模式（基于真实 VideoKit DOM / CSS 类精准隐藏无用模块与冗余列，
    //    100% 完整保留人声-断行文案、SRT字幕、一键/并发对齐字幕等核对与识别功能）
    // ═══════════════════════════════════════════════════════════════════════
    const FLOWCUE_SLIM_MODE_KEY = 'flowcue_reels_slim_mode';
    const SLIM_HIDDEN_TAB_PATTERNS = [
        /大批量制作/,
        /大量制作/,
        /文本拼接/,
        /文案拼接/,
        /模板库/,
        /加载自动剪辑批量工程/,
        /^batch[-_]?create$/i,
        /^text[-_]?concat$/i,
        /^template[-_]?library$/i,
        /^templates$/i,
    ];
    const SLIM_HIDDEN_COL_CLASSES = [
        'rbt-col-hook',
        'rbt-col-clippool',
        'rbt-col-bgclipsettings',
        'rbt-col-contentvideo',
        'rbt-col-cvtrim',
        'rbt-col-cvcrop',
        'rbt-col-cvblurbg',
        'rbt-col-cvscale',
        'rbt-col-cvpos',
        'rbt-col-cvvol',
    ];
    // 严格保护白名单：人声断行文案、SRT字幕、音频文件、背景基础参数、预设列永不在精简模式被隐藏
    const SLIM_PROTECTED_COL_CLASSES = new Set([
        'rbt-col-drag',
        'rbt-col-chk',
        'rbt-col-num',
        'rbt-col-act',
        'rbt-col-insert',
        'rbt-col-tpl',
        'rbt-col-dur',
        'rbt-col-exportname',
        'rbt-col-bg',
        'rbt-col-bgscale',
        'rbt-col-bgdurscale',
        'rbt-col-bgvol',
        'rbt-col-bgm',
        'rbt-col-ai_script',
        'rbt-col-tts_text',
        'rbt-col-txtcontent',
        'rbt-col-tts_voice',
        'rbt-col-srt',
        'rbt-col-audio',
        'rbt-col-voicevol',
        'rbt-col-audiodurscale',
    ]);
    const SLIM_HIDDEN_COL_PATTERNS = [
        /前置钩/,
        /前置hook/i,
        /前置片头/,
        /背景片段池/,
        /背景池剪辑/,
        /内容视频/,
    ];
    const SLIM_HIDDEN_MORE_TOOL_PATTERNS = [
        /大批量制作/,
        /大量制作/,
        /文本拼接/,
        /文案拼接/,
        /模板库/,
        /前置钩/,
        /前置hook/i,
    ];

    function getReelsSlimMode() {
        try {
            const v = localStorage.getItem(FLOWCUE_SLIM_MODE_KEY);
            return v === null ? true : (v !== '0' && v !== 'false');
        } catch (_) {
            return true;
        }
    }

    function ensureReelsSlimModeStyle() {
        if (document.getElementById('flowcue-slim-mode-style')) return;
        const style = document.createElement('style');
        style.id = 'flowcue-slim-mode-style';
        const colSelectors = SLIM_HIDDEN_COL_CLASSES
            .map(cls => `body.flowcue-slim-mode #rbt-table .${cls}`)
            .join(',\n');
        style.textContent = `
            body.flowcue-slim-mode .nle-toolbar button[onclick*="_showBulkCreateModal"],
            body.flowcue-slim-mode .nle-toolbar button[onclick*="openAutoEditFromReels"],
            body.flowcue-slim-mode .nle-toolbar button[onclick*="openTemplateLibrary"],
            body.flowcue-slim-mode .nle-toolbar button[onclick*="loadAutoEditBatchReelsProject"],
            body.flowcue-slim-mode #rbt-bulk-create-btn,
            body.flowcue-slim-mode #rbt-paste-clip-ab,
            body.flowcue-slim-mode #rbt-import-material-groups-btn,
            body.flowcue-slim-mode #rbt-media-sidebar [data-filter="hook"],
            body.flowcue-slim-mode #reels-bg-clippool-container,
            body.flowcue-slim-mode #inspector-tab-background button[onclick*="reelsCopyCvToBgUI"],
            body.flowcue-slim-mode .flowcue-slim-hidden-node {
                display: none !important;
            }
            ${colSelectors} {
                display: none !important;
            }
            @keyframes flowcueAlignPulse {
                0% { box-shadow: 0 0 0 0 rgba(52, 211, 153, 0.85); }
                50% { box-shadow: 0 0 0 4px rgba(52, 211, 153, 0.45); }
                100% { box-shadow: 0 0 0 0 rgba(52, 211, 153, 0); }
            }
            .flowcue-align-highlight {
                outline: 2px solid #34d399 !important;
                outline-offset: -1px;
                animation: flowcueAlignPulse 1.2s ease-out 2;
            }
        `;
        (document.head || document.documentElement).appendChild(style);
    }

    function setSlimHiddenState(el, hide) {
        if (!el) return;
        if (hide) {
            if (el.dataset) el.dataset.flowcueSlimHidden = '1';
            if (el.classList && typeof el.classList.add === 'function') el.classList.add('flowcue-slim-hidden-node');
            if (el.style) el.style.display = 'none';
        } else if (el.dataset?.flowcueSlimHidden === '1' || el.classList?.contains?.('flowcue-slim-hidden-node')) {
            if (el.dataset) delete el.dataset.flowcueSlimHidden;
            if (el.classList && typeof el.classList.remove === 'function') el.classList.remove('flowcue-slim-hidden-node');
            if (el.style) el.style.display = '';
        }
    }

    function hasAnyClass(el, classSetOrList) {
        if (!el) return false;
        const clsAttr = String(el.className || el.getAttribute?.('class') || '');
        if (el.classList && typeof el.classList.contains === 'function') {
            for (const c of classSetOrList) {
                if (el.classList.contains(c)) return true;
            }
        }
        if (clsAttr) {
            const parts = clsAttr.split(/\s+/);
            for (const c of classSetOrList) {
                if (parts.includes(c)) return true;
            }
        }
        return false;
    }

    function applyReelsSlimMode(enabledOverride = null) {
        const enabled = enabledOverride === null ? getReelsSlimMode() : !!enabledOverride;
        ensureReelsSlimModeStyle();
        if (document.body && document.body.classList && typeof document.body.classList.toggle === 'function') {
            document.body.classList.toggle('flowcue-slim-mode', enabled);
        }

        // 1) 顶部 VideoKit 主工具栏 (.nle-toolbar) & 导航标签栏：隐藏「大量制作 / 文案拼接 / 模板库 / 加载自动剪辑批量工程」
        //    完整保留「🧹 清空」「📊 批量表格」「🎙️ 识别/核对字幕」「⚙️ 更多工具」与「字幕对齐 / SRT工具 / 设置」标签
        try {
            const toolbarAndTabs = document.querySelectorAll('.nle-toolbar button, button.tab, nav button, header .tab, [data-tab]');
            for (const btn of toolbarAndTabs) {
                if (!btn || btn.id === 'flowcue-quick-align-subtitles-btn') continue;
                const dtab = String(btn.getAttribute?.('data-tab') || '').trim();
                if (dtab === 'batch-reels' || dtab === 'subtitle' || dtab === 'srt-tools' || dtab === 'settings') continue;
                const txt = String(btn.textContent || '').replace(/\s+/g, '').trim();
                const onclickStr = String(btn.getAttribute?.('onclick') || '');
                const isUnusedOnclick = /_showBulkCreateModal|openAutoEditFromReels|openTemplateLibrary|loadAutoEditBatchReelsProject/.test(onclickStr);
                const shouldHide = isUnusedOnclick || SLIM_HIDDEN_TAB_PATTERNS.some(re => re.test(txt) || re.test(dtab));
                if (shouldHide) {
                    setSlimHiddenState(btn, enabled);
                }
            }
        } catch (_) {}

        // 2) 「更多工具」下拉菜单：仅隐藏无用入口，100% 保留「工作模式 / 素材导入 / SRT工具 / 对齐字幕」
        try {
            const menuItems = document.querySelectorAll('#reels-more-tools-dropdown .reels-dropdown-item, .more-tools-menu button, .more-tools-menu a, [class*="more-tool"] button, .dropdown-menu button');
            for (const item of menuItems) {
                const txt = String(item.textContent || '').replace(/\s+/g, '').trim();
                if (SLIM_HIDDEN_MORE_TOOL_PATTERNS.some(re => re.test(txt))) {
                    setSlimHiddenState(item, enabled);
                }
            }
        } catch (_) {}

        // 3) 批量表格操作面板：隐藏「大量制作 / 剪辑文案A/B / 导入素材组」及「内容视频」批量参数子行
        //    （严禁触碰「人声工具 / 对齐设定 / 粘贴人声-断行文案 / 一键对齐字幕 / 并发对齐字幕」）
        try {
            for (const id of ['rbt-bulk-create-btn', 'rbt-paste-clip-ab', 'rbt-import-material-groups-btn', 'reels-bg-clippool-container']) {
                const el = document.getElementById(id);
                if (el) setSlimHiddenState(el, enabled);
            }
            const cvSubgroups = document.querySelectorAll('.rbt-group-batch-settings .rbt-batch-subgroup');
            for (const sg of cvSubgroups) {
                const label = String(sg.textContent || '').replace(/\s+/g, '').trim();
                if (label === '内容视频') {
                    const prev = sg.previousElementSibling;
                    if (prev && hasAnyClass(prev, ['rbt-batch-rowbreak'])) {
                        setSlimHiddenState(prev, enabled);
                    }
                    let node = sg;
                    while (node) {
                        if (node !== sg && hasAnyClass(node, ['rbt-batch-rowbreak'])) break;
                        setSlimHiddenState(node, enabled);
                        node = node.nextElementSibling;
                    }
                }
            }
            // 右侧属性栏：隐藏「2. 内容视频设置」折叠块（保留「1. 背景素材设置」中的缩放/时长/音量）
            const bgInspector = document.getElementById('inspector-tab-background');
            if (bgInspector && typeof bgInspector.querySelectorAll === 'function') {
                const detailsList = bgInspector.querySelectorAll('details');
                for (const det of detailsList) {
                    const sumText = String(det.querySelector?.('summary')?.textContent || '');
                    const hasCvPath = !!(det.querySelector && det.querySelector('#reels-cv-path-ui'));
                    if (hasCvPath || /内容视频设置/.test(sumText)) {
                        setSlimHiddenState(det, enabled);
                    }
                }
                const copyCvBtns = bgInspector.querySelectorAll('button[onclick*="reelsCopyCvToBgUI"]');
                for (const b of copyCvBtns) setSlimHiddenState(b, enabled);
            }
        } catch (_) {}

        // 4) 批量表格 (#rbt-table)：优先按 VideoKit 真实语义列类名 + 表头名称双保险隐藏无用列
        //    （严格保护人声-断行文案 / 人声-SRT字幕 / 人声-音频文件 / 背景时长·音量·缩放 / 预设列）
        try {
            const table = document.getElementById('rbt-table');
            if (table) {
                const ths = Array.from(table.querySelectorAll('thead tr th'));
                const hiddenColIndices = new Set();
                ths.forEach((th, colIdx) => {
                    if (hasAnyClass(th, SLIM_PROTECTED_COL_CLASSES)) {
                        setSlimHiddenState(th, false);
                        return;
                    }
                    const label = String(th.textContent || '').replace(/\s+/g, '').trim();
                    const isUnused = hasAnyClass(th, SLIM_HIDDEN_COL_CLASSES) || SLIM_HIDDEN_COL_PATTERNS.some(re => re.test(label));
                    if (isUnused) {
                        hiddenColIndices.add(colIdx);
                        setSlimHiddenState(th, enabled);
                    }
                });
                const bodyRows = table.querySelectorAll('tbody tr');
                for (const tr of bodyRows) {
                    const tds = Array.from(tr.children || []);
                    tds.forEach((td, colIdx) => {
                        if (!td) return;
                        if (hasAnyClass(td, SLIM_PROTECTED_COL_CLASSES)) {
                            setSlimHiddenState(td, false);
                            return;
                        }
                        if (hiddenColIndices.has(colIdx) || hasAnyClass(td, SLIM_HIDDEN_COL_CLASSES)) {
                            setSlimHiddenState(td, enabled);
                        }
                    });
                }
            }
        } catch (_) {}

        return enabled;
    }

    window.flowcueSetSlimMode = function (enabled) {
        const val = !!enabled;
        try { localStorage.setItem(FLOWCUE_SLIM_MODE_KEY, val ? '1' : '0'); } catch (_) {}
        return applyReelsSlimMode(val);
    };
    window.flowcueGetSlimMode = getReelsSlimMode;

    // ═══════════════════════════════════════════════════════════════════════
    // 8B. 外部拖入视频「🎙️ 识别/核对字幕」直达入口与智能识别源防错保护
    //     解决：外部拖入带声视频时，对齐源误停留在「人声-音频文件(MP3)」导致无法对齐，
    //     以及工具栏缺少直达批量表格「人声-断行文案 + 一键对齐字幕」快捷入口的问题。
    // ═══════════════════════════════════════════════════════════════════════
    function autoSelectAlignSourceForExternalVideos(options = {}) {
        const selectEl = document.getElementById('rbt-align-source');
        if (!selectEl) return { changed: false, source: '' };

        const tasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
        const targetIndex = Number.isInteger(options.targetIndex) ? options.targetIndex : -1;
        const forceAll = !!options.forceAll;
        let candidates = [];
        if (targetIndex >= 0 && targetIndex < tasks.length) {
            candidates = [tasks[targetIndex]];
        } else {
            const unaligned = tasks.filter(t => t && !t.aligned && !t.srtPath);
            candidates = (!forceAll && unaligned.length > 0) ? unaligned : tasks.filter(Boolean);
        }
        if (candidates.length === 0) {
            return { changed: false, source: selectEl.value || 'video' };
        }

        const anyVideo = candidates.some(t => !!(t.bgPath || t.videoPath));
        const anyAudio = candidates.some(t => !!t.audioPath);
        const curVal = selectEl.value || 'video';
        let nextVal = curVal;

        if (curVal === 'audio' && !anyAudio && anyVideo) {
            nextVal = 'video';
        } else if (curVal === 'video' && !anyVideo && anyAudio) {
            nextVal = 'audio';
        }

        if (nextVal !== curVal) {
            selectEl.value = nextVal;
            try { localStorage.setItem('rbt_align_source', nextVal); } catch (_) {}
            try { selectEl.dispatchEvent(new Event('change', { bubbles: true })); } catch (_) {}
            if (options.notify && typeof showToast === 'function') {
                const msg = nextVal === 'video'
                    ? '🎙️ 检测到外部视频无独立人声轨，已自动切换为「背景视频对齐」'
                    : '🎙️ 检测到独立人声音频文件，已自动切换为「人声-音频文件对齐」';
                showToast(msg, 'info', 3200);
            }
            return { changed: true, source: nextVal };
        }
        return { changed: false, source: curVal };
    }

    function bindBatchTableAlignGuard() {
        const container = getBatchTableContainerEl();
        if (!container || container.dataset.flowcueAlignGuardBound === '1') return;
        container.dataset.flowcueAlignGuardBound = '1';
        container.addEventListener('click', (e) => {
            const target = e.target;
            if (!target || typeof target.closest !== 'function') return;
            const batchBtn = target.closest('#rbt-align-all-btn, #rbt-align-multikey-btn');
            if (batchBtn) {
                const forceRealign = !!document.getElementById('rbt-force-realign')?.checked;
                const forceTranscribe = !!document.getElementById('rbt-force-transcribe')?.checked;
                autoSelectAlignSourceForExternalVideos({ forceAll: forceRealign || forceTranscribe, notify: true });
                return;
            }
            const rowBtn = target.closest('.rbt-row-realign-btn');
            if (rowBtn) {
                const idx = parseInt(rowBtn.dataset?.idx ?? rowBtn.getAttribute?.('data-idx') ?? '-1', 10);
                if (Number.isInteger(idx) && idx >= 0) {
                    autoSelectAlignSourceForExternalVideos({ targetIndex: idx, notify: true });
                }
            }
        }, true);
    }

    function openQuickSubtitleAlignWorkflow() {
        try {
            const container = document.getElementById('reels-batch-table-container');
            const isOpen = !!(
                (typeof _batchTableState === 'object' && _batchTableState && _batchTableState.visible) ||
                (container && container.style && container.style.display && container.style.display !== 'none')
            );
            if (!isOpen && typeof window.reelsToggleBatchTable === 'function') {
                window.reelsToggleBatchTable();
            }
        } catch (_) {}

        setTimeout(() => {
            try {
                // 若操作面板处于收起状态，自动展开让「对齐设定 / 一键对齐字幕」立刻可见
                const actionsPanel = document.querySelector('#reels-batch-table-container .rbt-actions-panel, .rbt-actions-panel');
                const toggleBtn = document.getElementById('rbt-toggle-actions-btn');
                if (actionsPanel && actionsPanel.style && actionsPanel.style.display === 'none' && toggleBtn) {
                    toggleBtn.click();
                }
                applyReelsSlimMode();
                bindBatchTableAlignGuard();
                autoSelectAlignSourceForExternalVideos({ notify: true });

                // 滚动表格到「人声-断行文案」列并高亮提示
                const txtTh = document.querySelector('#rbt-table thead th.rbt-col-txtcontent');
                if (txtTh && typeof txtTh.scrollIntoView === 'function') {
                    txtTh.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
                    txtTh.classList.add('flowcue-align-highlight');
                    setTimeout(() => txtTh.classList.remove('flowcue-align-highlight'), 2600);
                }
                const alignBtn = document.getElementById('rbt-align-all-btn');
                if (alignBtn) {
                    alignBtn.classList.add('flowcue-align-highlight');
                    setTimeout(() => alignBtn.classList.remove('flowcue-align-highlight'), 2600);
                }
                if (typeof showToast === 'function') {
                    showToast('🎙️ 请在「人声-断行文案」列粘贴文案（或勾选「允许无文案盲转」），再点击「一键对齐字幕」即可识别并核对字幕！', 'info', 4500);
                }
            } catch (_) {}
        }, 120);
    }

    function ensureQuickSubtitleAlignButton() {
        try {
            if (document.getElementById('flowcue-quick-align-subtitles-btn')) return;
            const toolbar = document.querySelector('.nle-toolbar');
            if (!toolbar) return;
            const batchBtn = toolbar.querySelector('button[onclick*="reelsToggleBatchTable"]');
            const btn = document.createElement('button');
            btn.id = 'flowcue-quick-align-subtitles-btn';
            btn.type = 'button';
            btn.className = 'btn btn-secondary';
            btn.style.cssText = 'font-size:11px;padding:4px 9px;background:linear-gradient(135deg,#059669,#10b981);color:#fff;font-weight:700;border:none;cursor:pointer;';
            btn.title = '为外部拖入视频或当前任务识别/核对并添加字幕（直达批量表格「人声-断行文案」与「一键对齐字幕」）';
            btn.textContent = '🎙️ 识别/核对字幕';
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                openQuickSubtitleAlignWorkflow();
            });
            if (batchBtn && batchBtn.parentElement) {
                batchBtn.insertAdjacentElement('afterend', btn);
            } else {
                const row = toolbar.firstElementChild || toolbar;
                row.appendChild(btn);
            }
        } catch (_) {}
    }

    window.flowcueOpenQuickSubtitleAlign = openQuickSubtitleAlignWorkflow;

    // ═══════════════════════════════════════════════════════════════════════
    // 9. FlowCue 透明 PNG 标题卡片 & 电话卡片自动注入覆层轨
    // ═══════════════════════════════════════════════════════════════════════
    function toLocalMediaFileUrl(rawPath) {
        const s = String(rawPath || '').trim();
        if (!s) return '';
        if (/^(?:local-media|https?|blob|data):\/\//i.test(s)) return s;
        // 若传入已被编码的 file:///...，先还原为真实本地路径再交给 VideoKit 原生 toFileUrl，避免双重编码导致中文路径加载失败
        let nativePath = s;
        if (/^file:\/\//i.test(nativePath)) {
            try {
                let stripped = nativePath.replace(/^file:\/\//i, '');
                if (/^\/[A-Za-z]:/.test(stripped)) stripped = stripped.slice(1);
                nativePath = decodeURIComponent(stripped);
            } catch (_) {
                nativePath = nativePath.replace(/^file:\/+/i, '');
            }
        }
        try {
            // 与 VideoKit「+ 贴图 / + 素材」100% 同一条原生路径转换通道
            if (window.electronAPI && typeof window.electronAPI.toFileUrl === 'function') {
                const conv = window.electronAPI.toFileUrl(nativePath);
                if (conv) return String(conv);
            }
        } catch (_) {}
        try {
            if (window.electronAPI && typeof window.electronAPI.toLocalMediaUrl === 'function') {
                const conv = window.electronAPI.toLocalMediaUrl(nativePath);
                if (conv) return String(conv);
            }
        } catch (_) {}
        let slashPath = nativePath.replace(/\\/g, '/');
        if (/^[A-Za-z]:/.test(slashPath)) slashPath = '/' + slashPath;
        return `local-media://${slashPath}`;
    }

    function syncSelectedTaskLiveOverlayMgr(task, taskIdx = -1) {
        try {
            const state = window._reelsState;
            if (!state || !task) return;
            const tasks = Array.isArray(state.tasks) ? state.tasks : [];
            const idx = taskIdx >= 0 ? taskIdx : tasks.indexOf(task);
            if (idx < 0 || state.selectedIdx !== idx) return;

            const freshList = Array.isArray(task.overlays) ? [...task.overlays] : [];
            // 关键：PreviewV2 与 ReelsRenderPlan 读取的是 _reelsState.overlayProxy.overlayMgr.overlays
            if (state.overlayProxy && state.overlayProxy.overlayMgr) {
                if (!state._coverEditMode) {
                    state.overlayProxy.overlayMgr.overlays = freshList;
                }
            }
            if (state.overlayPanel?.videoCanvas?.overlayMgr &&
                state.overlayPanel.videoCanvas.overlayMgr !== state.overlayProxy?.overlayMgr) {
                if (!state._coverEditMode) {
                    state.overlayPanel.videoCanvas.overlayMgr.overlays = freshList;
                }
            }
            if (typeof _syncSelectedTaskOverlayMgrIfNeeded === 'function') {
                try { _syncSelectedTaskOverlayMgrIfNeeded(idx); } catch (_) {}
            } else if (typeof window._syncSelectedTaskOverlayMgrIfNeeded === 'function') {
                try { window._syncSelectedTaskOverlayMgrIfNeeded(idx); } catch (_) {}
            }
            if (state.overlayPanel && typeof state.overlayPanel._refreshList === 'function') {
                state.overlayPanel._refreshList();
            }
        } catch (err) {
            console.warn('[FlowCue] syncSelectedTaskLiveOverlayMgr warning:', err);
        }
    }

    function preloadCardOverlayImagesAndRefresh(overlays) {
        if (!Array.isArray(overlays) || overlays.length === 0) return;
        const triggerRepaint = () => {
            try {
                if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.render === 'function') {
                    window.ReelsPreviewV2.render();
                }
                if (typeof window.reelsUpdatePreview === 'function') {
                    window.reelsUpdatePreview(true);
                }
            } catch (_) {}
        };
        for (const ov of overlays) {
            const url = String(ov?.content || '').trim();
            if (!url || ov?.type !== 'image') continue;
            try {
                const img = new Image();
                img.onload = () => triggerRepaint();
                img.src = url;
            } catch (_) {}
        }
    }

    function buildNativeCardOverlayObject(cardSpec, taskDurationSec) {
        const kind = String(cardSpec._flowcueCardKind || cardSpec.kind || 'title_card');
        const label = String(cardSpec.label || (kind === 'phone_card' ? '📞 电话卡片' : '🏷️ 标题卡片'));
        const filePath = String(cardSpec.filePath || cardSpec.path || '').trim();
        if (!filePath) return null;

        const mediaUrl = toLocalMediaFileUrl(filePath);
        const startSec = Math.max(0, Number(cardSpec.startTime ?? cardSpec.start ?? 0) || 0);
        let endSec = Number(cardSpec.endTime ?? cardSpec.end ?? 0) || 0;
        if (endSec <= 0) {
            endSec = (taskDurationSec && taskDurationSec > startSec + 0.1)
                ? Number(taskDurationSec.toFixed(2))
                : 9999;
        }
        if (endSec <= startSec + 0.05) return null;

        const initOpts = {
            content: mediaUrl,
            x: 0,
            y: 0,
            w: 1080,
            h: 1920,
            opacity: 255,
            scale: 1.0,
            rotation: 0,
            start: startSec,
            end: endSec,
            flip_x: false,
            flip_y: false,
            keep_aspect: true,
            blend_mode: 'source-over',
        };

        let ov = null;
        // 1. 优先使用 VideoKit 原生工厂 window.ReelsOverlay.createImageOverlay（保证字段与手点「+ 贴图」100% 一致）
        if (window.ReelsOverlay && typeof window.ReelsOverlay.createImageOverlay === 'function') {
            try {
                ov = window.ReelsOverlay.createImageOverlay(initOpts);
            } catch (_) {
                ov = null;
            }
        }
        if (!ov || typeof ov !== 'object') {
            ov = {
                id: `ov_fc_${kind}_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
                type: 'image',
                transition_preset: 'none',
                transition_duration: 0.35,
                anim_in_type: 'none',
                anim_out_type: 'none',
                anim_in_duration: 0.3,
                anim_out_duration: 0.3,
                ...initOpts,
            };
        }

        // 严格写入 VideoKit 渲染器与右侧属性栏所读取的规范字段（w/h 为 1080×1920、opacity 为 255、above_subtitle 为 true）
        ov.type = 'image';
        ov.content = mediaUrl;
        ov.filePath = filePath;
        ov.name = label;
        ov.label = label;
        ov.x = 0;
        ov.y = 0;
        ov.w = 1080;
        ov.h = 1920;
        ov.scale = 1.0;
        ov.opacity = 255;
        ov.rotation = 0;
        ov.keep_aspect = true;
        ov.blend_mode = 'source-over';
        ov.start = startSec;
        ov.end = endSec;
        ov.disabled = false;
        ov.fixed_text = true;
        ov.above_subtitle = true;
        ov._flowcueCardKind = kind;
        return ov;
    }

    function _isFlowcueManagedCardOverlay(ov, kindFilterSet = null) {
        if (!ov || typeof ov !== 'object' || ov.type !== 'image') return false;
        let kind = String(ov._flowcueCardKind || '').trim();
        if (!kind) {
            const lbl = String(ov.name || ov.label || '').trim();
            if (/^🏷️\s*标题卡片/.test(lbl)) kind = 'title_card';
            else if (/^📞\s*电话卡片/.test(lbl)) kind = 'phone_card';
        }
        if (!kind) return false;
        return kindFilterSet ? kindFilterSet.has(kind) : true;
    }

    function repairLegacyFlowcueCardOverlaysInTasks() {
        try {
            const tasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
            let fixed = 0;
            for (const task of tasks) {
                if (!task || !Array.isArray(task.overlays)) continue;
                for (const ov of task.overlays) {
                    if (!_isFlowcueManagedCardOverlay(ov)) continue;
                    let changed = false;
                    const rawSrc = String(ov.filePath || ov.content || '').trim();
                    if (rawSrc && (!ov.content || /^file:\/\//i.test(String(ov.content)))) {
                        const fixedUrl = toLocalMediaFileUrl(rawSrc);
                        if (fixedUrl && fixedUrl !== ov.content) {
                            ov.content = fixedUrl;
                            changed = true;
                        }
                    }
                    if (!Number.isFinite(Number(ov.w)) || Number(ov.w) < 200 || !Number.isFinite(Number(ov.h)) || Number(ov.h) < 200) {
                        ov.x = 0;
                        ov.y = 0;
                        ov.w = 1080;
                        ov.h = 1920;
                        ov.scale = 1.0;
                        delete ov.width;
                        delete ov.height;
                        changed = true;
                    }
                    if (Number(ov.opacity) <= 1.0 && Number(ov.opacity) > 0) {
                        ov.opacity = 255;
                        changed = true;
                    }
                    if (typeof ov.above_subtitle !== 'boolean') {
                        ov.above_subtitle = true;
                        changed = true;
                    }
                    if (changed) fixed++;
                }
            }
            if (fixed > 0 && window._reelsState) {
                const selIdx = window._reelsState.selectedIdx;
                const selTask = selIdx >= 0 ? tasks[selIdx] : null;
                if (selTask) {
                    syncSelectedTaskLiveOverlayMgr(selTask, selIdx);
                    preloadCardOverlayImagesAndRefresh(selTask.overlays);
                }
            }
        } catch (_) {}
    }

    function injectReelsCardOverlaysIntoTask(task, cardSpecs) {
        if (!task || !Array.isArray(cardSpecs) || cardSpecs.length === 0) return 0;
        if (!Array.isArray(task.overlays)) task.overlays = [];

        const taskDur = Number(task.duration || task.outputDuration || task.autoEditProject?.outputDuration || 0) ||
            (Array.isArray(task.segments) && task.segments.length > 0
                ? Math.max(0, ...task.segments.map(s => Number(s?.end || 0)))
                : 0);

        const incomingKinds = new Set(cardSpecs.map(c => String(c?._flowcueCardKind || c?.kind || '')).filter(Boolean));
        const removedIds = new Set();
        // 替换同类 FlowCue 卡片覆层，保留用户自己添加的其他覆层
        task.overlays = task.overlays.filter(ov => {
            if (_isFlowcueManagedCardOverlay(ov, incomingKinds)) {
                if (ov.id) removedIds.add(`overlay:${ov.id}`);
                return false;
            }
            return true;
        });
        if (Array.isArray(task.visualOverlayOrder) && removedIds.size > 0) {
            task.visualOverlayOrder = task.visualOverlayOrder.filter(k => !removedIds.has(k));
        }

        const newlyAdded = [];
        for (const spec of cardSpecs) {
            if (!spec || typeof spec !== 'object') continue;
            const built = buildNativeCardOverlayObject(spec, taskDur);
            if (built) {
                task.overlays.push(built);
                newlyAdded.push(built);
            }
        }
        const added = newlyAdded.length;

        // 立即预加载透明 PNG 图片并在解码完成后重绘画布
        preloadCardOverlayImagesAndRefresh(newlyAdded);

        // 若该任务当前正被选中，必须同步写入 _reelsState.overlayProxy.overlayMgr.overlays 并刷新面板/时间线/预览
        try {
            const state = window._reelsState;
            const idx = state && Array.isArray(state.tasks) ? state.tasks.indexOf(task) : -1;
            if (idx >= 0 && state.selectedIdx === idx) {
                syncSelectedTaskLiveOverlayMgr(task, idx);
                if (typeof _updateTimelineForTask === 'function') {
                    _updateTimelineForTask(task);
                } else if (typeof window._updateTimelineForTask === 'function') {
                    window._updateTimelineForTask(task);
                }
                if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.render === 'function') {
                    window.ReelsPreviewV2.render();
                }
                if (typeof window.reelsUpdatePreview === 'function') {
                    window.reelsUpdatePreview(true);
                }
            }
        } catch (_) {}
        return added;
    }

    window.flowcueInjectReelsCardOverlays = injectReelsCardOverlaysIntoTask;
    window.flowcueRepairLegacyCardOverlays = repairLegacyFlowcueCardOverlaysInTasks;

    // ═══════════════════════════════════════════════════════════════════════
    // 9B. 批量Reels 一键自动配装（纯软件原子执行）：
    //     字幕预设匹配应用 + 标题卡片(0→标题结束秒) + 删/隐开头字幕(0~标题结束秒，无损可还原) + 电话卡片(30s→片尾)
    // ═══════════════════════════════════════════════════════════════════════
    function cloneJsonSafe(obj) {
        try {
            return JSON.parse(JSON.stringify(obj));
        } catch (_) {
            return null;
        }
    }

    function trimLeadingSubtitlesForTask(task, cutoffSec) {
        const cutoff = Number(cutoffSec || 0);
        if (!task || !Number.isFinite(cutoff) || cutoff <= 0.05) {
            return {
                applied: false,
                removedCount: 0,
                trimmedCount: 0,
                remainingCount: Array.isArray(task?.segments) ? task.segments.length : 0,
                cutoffSec: 0,
            };
        }

        const currentSegs = Array.isArray(task.segments) ? task.segments : [];
        // 首次裁切前完整备份原字幕；若外部重新对齐导致段数增加，也同步刷新备份
        if (!Array.isArray(task._flowcueOriginalSegments) ||
            (currentSegs.length > task._flowcueOriginalSegments.length && !task._flowcueSubTrimCutoffSec)) {
            task._flowcueOriginalSegments = cloneJsonSafe(currentSegs) || [];
        }
        const sourceSegs = cloneJsonSafe(task._flowcueOriginalSegments) || [];
        if (sourceSegs.length === 0) {
            return { applied: false, removedCount: 0, trimmedCount: 0, remainingCount: 0, cutoffSec: cutoff };
        }

        const kept = [];
        let removedCount = 0;
        let trimmedCount = 0;
        const EPS_END = 0.08;
        const EPS_START = 0.05;

        for (const seg of sourceSegs) {
            if (!seg || typeof seg !== 'object') continue;
            const s = Number(seg.start ?? 0);
            const e = Number(seg.end ?? s);

            // 1) 完全落在 0 ~ cutoff 区间内的标题字幕：直接移除
            if (e <= cutoff + EPS_END) {
                removedCount++;
                continue;
            }

            // 2) 跨越 cutoff 边界的过渡字幕句：优先按逐词时间戳精准截掉前半截标题词
            if (s < cutoff - EPS_START && e > cutoff + EPS_END) {
                if (Array.isArray(seg.words) && seg.words.length > 0) {
                    const keptWords = seg.words.filter((w) => {
                        const ws = Number(w?.start ?? 0);
                        const we = Number(w?.end ?? ws);
                        const mid = (ws + we) * 0.5;
                        return we > cutoff + EPS_START && mid >= cutoff - 0.04;
                    });
                    if (keptWords.length === 0) {
                        removedCount++;
                        continue;
                    }
                    if (keptWords.length < seg.words.length) {
                        const nextStart = Math.max(cutoff, Number(keptWords[0]?.start ?? cutoff));
                        seg.words = keptWords;
                        seg.start = Number(nextStart.toFixed(3));
                        const rebuiltText = keptWords
                            .map((w) => String(w?.word ?? w?.text ?? '').trim())
                            .filter(Boolean)
                            .join(' ');
                        if (rebuiltText) {
                            seg.text = rebuiltText;
                            if (typeof seg.edited_text === 'string') {
                                seg.edited_text = rebuiltText;
                            }
                        }
                        trimmedCount++;
                        kept.push(seg);
                        continue;
                    }
                    seg.start = Number(Math.max(cutoff, Number(keptWords[0]?.start ?? s)).toFixed(3));
                    kept.push(seg);
                    continue;
                }

                // 无逐词时间戳兜底：超过 55% 落在标题期间则整条移除，否则将起点推后到 cutoff
                const dur = Math.max(0.001, e - s);
                if ((cutoff - s) / dur >= 0.55) {
                    removedCount++;
                    continue;
                }
                seg.start = Number(cutoff.toFixed(3));
                trimmedCount++;
                kept.push(seg);
                continue;
            }

            // 3) 标题结束之后的正文字幕：完整保留
            kept.push(seg);
        }

        kept.forEach((seg, i) => {
            if (typeof seg.index === 'number') seg.index = i;
        });

        task.segments = kept;
        task._flowcueSubTrimCutoffSec = Number(cutoff.toFixed(2));
        try {
            if (typeof window.reelsArchiveTaskToActiveBatchTab === 'function') {
                window.reelsArchiveTaskToActiveBatchTab(task);
            }
        } catch (_) {}

        return {
            applied: removedCount > 0 || trimmedCount > 0,
            removedCount,
            trimmedCount,
            remainingCount: kept.length,
            cutoffSec: Number(cutoff.toFixed(2)),
        };
    }

    function restoreLeadingSubtitlesForTask(task) {
        if (!task || !Array.isArray(task._flowcueOriginalSegments)) {
            return { restored: false, segmentCount: Array.isArray(task?.segments) ? task.segments.length : 0 };
        }
        task.segments = cloneJsonSafe(task._flowcueOriginalSegments) || [];
        delete task._flowcueSubTrimCutoffSec;
        try {
            if (typeof window.reelsArchiveTaskToActiveBatchTab === 'function') {
                window.reelsArchiveTaskToActiveBatchTab(task);
            }
        } catch (_) {}
        return { restored: true, segmentCount: task.segments.length };
    }

    function restoreAllTrimmedSubtitles() {
        const state = window._reelsState;
        const tasks = Array.isArray(state?.tasks) ? state.tasks : [];
        let restoredTasks = 0;
        for (const t of tasks) {
            if (t && Array.isArray(t._flowcueOriginalSegments) && t._flowcueSubTrimCutoffSec) {
                const r = restoreLeadingSubtitlesForTask(t);
                if (r.restored) restoredTasks++;
            }
        }
        if (restoredTasks > 0) {
            try {
                const selTask = state && state.selectedIdx >= 0 ? tasks[state.selectedIdx] : null;
                if (selTask && typeof window._updateTimelineForTask === 'function') {
                    window._updateTimelineForTask(selTask);
                }
                if (typeof window._renderTaskList === 'function') window._renderTaskList();
                if (typeof window._renderBatchTable === 'function') window._renderBatchTable();
                if (typeof window.reelsUpdatePreview === 'function') window.reelsUpdatePreview(true);
                if (typeof window._batchAutoSave === 'function') window._batchAutoSave({ skipSync: true });
                if (typeof window.__flowcueBackupStorageNow === 'function') window.__flowcueBackupStorageNow();
                if (typeof showToast === 'function') {
                    showToast(`↩️ 已恢复 ${restoredTasks} 个任务的原始开头字幕`, 'info', 3000);
                }
            } catch (_) {}
        }
        return { ok: true, restoredTasks };
    }

    function getAutoConfigureContext() {
        const state = window._reelsState;
        const tasks = Array.isArray(state?.tasks) ? state.tasks : [];
        const subtitlePresets = getAllSubtitlePresetNames();
        const taskInfos = tasks.map((t, index) => {
            const origOrCurSegs = Array.isArray(t?._flowcueOriginalSegments) && t._flowcueOriginalSegments.length > 0
                ? t._flowcueOriginalSegments
                : (Array.isArray(t?.segments) ? t.segments : []);
            const maxSegEnd = origOrCurSegs.length > 0
                ? Math.max(0, ...origOrCurSegs.map((s) => Number(s?.end || 0)))
                : 0;
            const dur = Number(t?.duration || t?.outputDuration || t?.autoEditProject?.outputDuration || 0) || maxSegEnd || 0;
            return {
                index,
                id: String(t?.id || ''),
                fileName: String(t?.fileName || ''),
                baseName: String(t?.baseName || ''),
                customExportName: String(t?.customExportName || ''),
                videoPath: String(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || ''),
                bgPath: String(t?.bgPath || ''),
                srtPath: String(t?.srtPath || ''),
                duration: dur,
                currentSubtitlePreset: String(t?._subtitlePreset || ''),
                trimmedCutoffSec: Number(t?._flowcueSubTrimCutoffSec || 0) || 0,
                hasOriginalSegmentsBackup: Array.isArray(t?._flowcueOriginalSegments),
                segments: origOrCurSegs.slice(0, 35).map((seg) => ({
                    start: Number(seg?.start || 0),
                    end: Number(seg?.end || 0),
                    text: String(seg?.edited_text || seg?.text || ''),
                    words: Array.isArray(seg?.words)
                        ? seg.words.slice(0, 40).map((w) => ({
                            word: String(w?.word ?? w?.text ?? ''),
                            start: Number(w?.start || 0),
                            end: Number(w?.end || 0),
                        })).filter((w) => w.word)
                        : [],
                })),
            };
        });
        return {
            ok: true,
            subtitlePresets,
            selectedIdx: state?.selectedIdx ?? -1,
            tasks: taskInfos,
        };
    }

    function applyAutoConfigurePlans(plans) {
        const state = window._reelsState;
        const tasks = Array.isArray(state?.tasks) ? state.tasks : [];
        const normPath = (p) => String(p || '').replace(/\\/g, '/').trim().toLowerCase();

        let updatedTasks = 0;
        let subtitlePresetsApplied = 0;
        let totalCardsInjected = 0;
        let tasksWithSubtitlesTrimmed = 0;
        let totalSubtitlesRemoved = 0;
        let totalSubtitlesTrimmed = 0;
        const details = [];

        for (const plan of (Array.isArray(plans) ? plans : [])) {
            if (!plan || typeof plan !== 'object') continue;
            let idx = -1;
            const pid = String(plan.taskId || '').trim();
            const pvp = normPath(plan.videoPath || '');
            if (pid) {
                idx = tasks.findIndex((t) => String(t?.id || '') === pid);
            }
            if (idx < 0 && pvp) {
                idx = tasks.findIndex((t) => normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || '') === pvp);
            }
            if (idx < 0 && Number.isInteger(plan.taskIndex) && plan.taskIndex >= 0 && plan.taskIndex < tasks.length) {
                idx = plan.taskIndex;
            }
            if (idx < 0 || !tasks[idx]) continue;

            const task = tasks[idx];
            let taskChanged = false;
            let appliedSub = '';
            let cardsCnt = 0;
            let trimInfo = { applied: false, removedCount: 0, trimmedCount: 0, cutoffSec: 0 };

            // 1. 应用字幕预设
            const wantSub = String(plan.subtitlePreset || '').trim();
            if (wantSub) {
                if (applySubtitlePresetToTaskRow(idx, wantSub)) {
                    appliedSub = String(task._subtitlePreset || wantSub);
                    if (typeof window._applySubtitlePresetToTask === 'function') {
                        try { window._applySubtitlePresetToTask(task, appliedSub); } catch (_) {}
                    }
                    subtitlePresetsApplied++;
                    taskChanged = true;
                }
            }

            // 2. 注入标题卡片 & 电话卡片覆层
            if (Array.isArray(plan.overlays) && plan.overlays.length > 0) {
                cardsCnt = injectReelsCardOverlaysIntoTask(task, plan.overlays);
                if (cardsCnt > 0) {
                    totalCardsInjected += cardsCnt;
                    taskChanged = true;
                }
            }

            // 3. 删除/截断 0s ~ 标题结束秒 之间的开头字幕
            const trimCutoff = Number(plan.trimSubtitleBeforeSec || 0);
            if (Number.isFinite(trimCutoff) && trimCutoff > 0.05) {
                trimInfo = trimLeadingSubtitlesForTask(task, trimCutoff);
                if (trimInfo.applied) {
                    tasksWithSubtitlesTrimmed++;
                    totalSubtitlesRemoved += trimInfo.removedCount;
                    totalSubtitlesTrimmed += trimInfo.trimmedCount;
                    taskChanged = true;
                }
            }

            if (taskChanged) {
                updatedTasks++;
            }
            details.push({
                taskIndex: idx,
                taskId: String(task.id || ''),
                subtitlePresetApplied: appliedSub,
                cardsInjected: cardsCnt,
                subtitlesRemoved: trimInfo.removedCount || 0,
                subtitlesTrimmed: trimInfo.trimmedCount || 0,
                trimCutoffSec: trimInfo.cutoffSec || 0,
            });
        }

        // 同步刷新当前选中任务的右侧属性栏、全样式预设下拉框、画布覆层管理器、时间线、批量表格与持久化备份
        if (updatedTasks > 0) {
            try {
                const selIdx = state?.selectedIdx ?? -1;
                const selTask = (selIdx >= 0 && selIdx < tasks.length) ? tasks[selIdx] : null;
                if (selTask) {
                    syncSelectedTaskLiveOverlayMgr(selTask, selIdx);
                    syncSelectedTaskSubtitlePresetUI(selTask);
                    if (typeof _updateTimelineForTask === 'function') {
                        _updateTimelineForTask(selTask);
                    } else if (typeof window._updateTimelineForTask === 'function') {
                        window._updateTimelineForTask(selTask);
                    }
                    preloadCardOverlayImagesAndRefresh(selTask.overlays);
                }
                if (typeof _renderTaskList === 'function') _renderTaskList();
                else if (typeof window._renderTaskList === 'function') window._renderTaskList();
                if (typeof _renderBatchTable === 'function') _renderBatchTable();
                else if (typeof window._renderBatchTable === 'function') window._renderBatchTable();
                if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.render === 'function') {
                    window.ReelsPreviewV2.render();
                }
                if (typeof window.reelsUpdatePreview === 'function') window.reelsUpdatePreview(true);
                setTimeout(() => {
                    try {
                        if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.render === 'function') {
                            window.ReelsPreviewV2.render();
                        }
                        if (typeof window.reelsUpdatePreview === 'function') window.reelsUpdatePreview(true);
                    } catch (_) {}
                }, 180);
                if (typeof _batchAutoSave === 'function') _batchAutoSave({ skipSync: true });
                else if (typeof window._batchAutoSave === 'function') window._batchAutoSave({ skipSync: true });
                if (typeof window.__flowcueBackupStorageNow === 'function') window.__flowcueBackupStorageNow();
                if (typeof showToast === 'function') {
                    showToast(
                        `⚡ 一键自动配装完成：更新 ${updatedTasks} 个任务（字幕预设 ${subtitlePresetsApplied} · 卡片 ${totalCardsInjected} 张 · 清理开头字幕 ${totalSubtitlesRemoved + totalSubtitlesTrimmed} 处）`,
                        'success',
                        4800
                    );
                }
            } catch (err) {
                console.warn('[FlowCue] post applyAutoConfigurePlans refresh warning:', err);
            }
        }

        return {
            ok: true,
            updatedTasks,
            subtitlePresetsApplied,
            totalCardsInjected,
            tasksWithSubtitlesTrimmed,
            totalSubtitlesRemoved,
            totalSubtitlesTrimmed,
            details,
        };
    }

    window.flowcueGetAutoConfigureContext = getAutoConfigureContext;
    window.flowcueApplyAutoConfigurePlans = applyAutoConfigurePlans;
    window.flowcueTrimLeadingSubtitlesForTask = trimLeadingSubtitlesForTask;
    window.flowcueRestoreLeadingSubtitlesForTask = restoreLeadingSubtitlesForTask;
    window.flowcueRestoreAllTrimmedSubtitles = restoreAllTrimmedSubtitles;

    // ═══════════════════════════════════════════════════════════════════════
    // 10. 批量Reels 核显/GPU 硬件加速默认策略与一键极速推荐（兼容 Intel QSV / NVENC / AMF / MF）
    // ═══════════════════════════════════════════════════════════════════════
    const HW_PROFILE_STORAGE_KEY = 'flowcue_reels_hw_profile_applied_v1';
    let _hwProfileInitStarted = false;
    let _lastHwExportProfile = null;

    function computeRecommendedReelsExportProfile(gpuInfo, logicalCores) {
        const cores = Math.max(2, Number(logicalCores) || Number(gpuInfo?.cpuCores) || Number(navigator?.hardwareConcurrency) || 8);
        const hasHw = Boolean(gpuInfo && gpuInfo.available);
        const engine = hasHw ? 'hardware' : 'pipeline';
        // Intel 12 代 i9 核显 QSV 实测 2 路并发总吞吐达 76.6 fps（接近 3 路 80.9 fps 峰值但内存与发热更稳）
        const concurrency = (hasHw && cores >= 8) ? 2 : (cores >= 12 ? 2 : 1);
        return {
            hasHw,
            engine,
            concurrency,
            useGPU: hasHw,
            encoderName: String(gpuInfo?.name || (hasHw ? '硬件编码' : 'CPU')),
            codec: String(gpuInfo?.codec || (hasHw ? 'gpu' : 'libx264')),
            cores,
        };
    }

    function _syncReelsExportDefaultBaselines(profile) {
        if (!profile) return;
        try {
            if (typeof REELS_EXPORT_SETTING_DEFAULTS === 'object' && REELS_EXPORT_SETTING_DEFAULTS) {
                REELS_EXPORT_SETTING_DEFAULTS['reels-export-engine'] = profile.engine;
                REELS_EXPORT_SETTING_DEFAULTS['reels-export-concurrency'] = String(profile.concurrency);
            }
        } catch (_) {}
    }

    function applyRecommendedReelsExportProfile(profile, options = {}) {
        if (!profile) return { applied: false };
        const force = Boolean(options.force);
        const persist = options.persist !== false;

        _syncReelsExportDefaultBaselines(profile);

        let alreadyApplied = false;
        try {
            alreadyApplied = Boolean(localStorage.getItem(HW_PROFILE_STORAGE_KEY));
        } catch (_) {}

        let changedEngine = false;
        let changedConcurrency = false;
        let changedGpu = false;

        const engineEl = document.getElementById('reels-export-engine');
        const concurrencyEl = document.getElementById('reels-export-concurrency');
        const concurrencyRangeEl = document.getElementById('reels-export-concurrency-range');
        const gpuCheckboxEl = document.getElementById('reels-use-gpu');

        if (force || !alreadyApplied) {
            if (engineEl && (force || engineEl.value === 'precise' || !engineEl.value)) {
                engineEl.value = profile.engine;
                changedEngine = true;
            }
            if (concurrencyEl && (force || String(concurrencyEl.value || '1') === '1') && profile.concurrency > 1) {
                concurrencyEl.value = String(profile.concurrency);
                if (concurrencyRangeEl) concurrencyRangeEl.value = String(profile.concurrency);
                changedConcurrency = true;
            }
            if (gpuCheckboxEl && profile.hasHw && !gpuCheckboxEl.checked) {
                gpuCheckboxEl.checked = true;
                changedGpu = true;
            }

            if (changedEngine || changedConcurrency || changedGpu) {
                try {
                    if (typeof window.reelsUpdateExportEngineUI === 'function') {
                        window.reelsUpdateExportEngineUI();
                    }
                } catch (_) {}
                try {
                    if (typeof _saveReelsExportSettings === 'function') {
                        _saveReelsExportSettings();
                    }
                } catch (_) {}
            }

            if (persist) {
                try {
                    localStorage.setItem(HW_PROFILE_STORAGE_KEY, JSON.stringify({
                        engine: profile.engine,
                        concurrency: profile.concurrency,
                        encoderName: profile.encoderName,
                        codec: profile.codec,
                        appliedAt: Date.now(),
                    }));
                } catch (_) {}
            }
        }

        renderHardwareAccelBadge(profile);
        return {
            applied: changedEngine || changedConcurrency || changedGpu,
            changedEngine,
            changedConcurrency,
            changedGpu,
            profile,
        };
    }

    function renderHardwareAccelBadge(profile) {
        if (!profile) return;
        try {
            const descEl = document.getElementById('reels-export-engine-desc');
            const engineEl = document.getElementById('reels-export-engine');
            const anchor = descEl || engineEl;
            if (!anchor || !anchor.parentElement) return;

            let badge = document.getElementById('flowcue-hw-accel-badge');
            if (!badge) {
                badge = document.createElement('button');
                badge.id = 'flowcue-hw-accel-badge';
                badge.type = 'button';
                badge.style.cssText = [
                    'display:inline-flex',
                    'align-items:center',
                    'gap:4px',
                    'padding:2px 7px',
                    'margin-left:4px',
                    'border-radius:10px',
                    'font-size:10px',
                    'font-weight:700',
                    'cursor:pointer',
                    'white-space:nowrap',
                    'border:1px solid rgba(56,189,248,0.45)',
                    'background:rgba(14,165,233,0.14)',
                    'color:#7dd3fc',
                ].join(';');
                badge.addEventListener('click', (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    if (!_lastHwExportProfile) return;
                    applyRecommendedReelsExportProfile(_lastHwExportProfile, { force: true, persist: true });
                    if (typeof showToast === 'function') {
                        const modeText = _lastHwExportProfile.hasHw ? '极速硬件' : '极速流水线';
                        showToast(
                            `⚡ 已一键应用加速方案：${modeText}（${_lastHwExportProfile.encoderName}）+ 并发 ${_lastHwExportProfile.concurrency}`,
                            'success',
                            3800
                        );
                    }
                });
                anchor.insertAdjacentElement('afterend', badge);
            }

            if (profile.hasHw) {
                badge.style.borderColor = 'rgba(56,189,248,0.5)';
                badge.style.background = 'rgba(14,165,233,0.16)';
                badge.style.color = '#7dd3fc';
                badge.textContent = `⚡ ${profile.encoderName} · 推荐并发 ${profile.concurrency}`;
                badge.title = `已启用 FlowCue 硬件编码与多核优化（点击一键恢复推荐极速配置：极速硬件 + 并发 ${profile.concurrency}）`;
            } else {
                badge.style.borderColor = 'rgba(250,204,21,0.45)';
                badge.style.background = 'rgba(234,179,8,0.14)';
                badge.style.color = '#fde047';
                badge.textContent = `⚡ 多核切片加速 · 推荐并发 ${profile.concurrency}`;
                badge.title = `未检测到硬件编码器，已启用多核切片 CPU 优化（点击一键恢复推荐配置：极速流水线 + 并发 ${profile.concurrency}）`;
            }
        } catch (_) {}
    }

    function ensureHardwareExportOptimization() {
        if (_lastHwExportProfile) {
            renderHardwareAccelBadge(_lastHwExportProfile);
            return;
        }
        if (_hwProfileInitStarted) return;
        const engineEl = document.getElementById('reels-export-engine');
        if (!engineEl || !window.electronAPI || typeof window.electronAPI.reelsComposeWysiwyg !== 'function') return;

        _hwProfileInitStarted = true;
        window.electronAPI.reelsComposeWysiwyg('probe-gpu', {})
            .then((gpuInfo) => {
                const profile = computeRecommendedReelsExportProfile(gpuInfo, navigator?.hardwareConcurrency);
                _lastHwExportProfile = profile;
                const res = applyRecommendedReelsExportProfile(profile, { force: false, persist: true });
                if (res.applied) {
                    console.log('[FlowCue-Reels] ⚡ 已自动启用硬件加速推荐导出配置:', JSON.stringify(profile));
                }
            })
            .catch((err) => {
                _hwProfileInitStarted = false;
                console.warn('[FlowCue-Reels] probe-gpu optimization warning:', err && err.message ? err.message : err);
            });
    }

    window.__flowcueTestHooks = window.__flowcueTestHooks || {};
    window.__flowcueTestHooks.installOverlayPresetUpdateFix = installOverlayPresetUpdateFix;
    window.__flowcueTestHooks.installSubtitlePresetExportImportFix = installSubtitlePresetExportImportFix;
    window.__flowcueTestHooks.installStyleScopeEnhancements = installStyleScopeEnhancements;
    window.__flowcueTestHooks.getOverlayStyleScope = getOverlayStyleScope;
    window.__flowcueTestHooks.getOverlayScopeTargetTasks = getOverlayScopeTargetTasks;
    window.__flowcueTestHooks.installVisualReviewHooks = installVisualReviewHooks;
    window.__flowcueTestHooks.buildDeleteDeferButtonsHtml = buildDeleteDeferButtonsHtml;
    window.__flowcueTestHooks.applyReelsSlimMode = applyReelsSlimMode;
    window.__flowcueTestHooks.autoSelectAlignSourceForExternalVideos = autoSelectAlignSourceForExternalVideos;
    window.__flowcueTestHooks.openQuickSubtitleAlignWorkflow = openQuickSubtitleAlignWorkflow;
    window.__flowcueTestHooks.injectReelsCardOverlaysIntoTask = injectReelsCardOverlaysIntoTask;
    window.__flowcueTestHooks.buildNativeCardOverlayObject = buildNativeCardOverlayObject;
    window.__flowcueTestHooks.repairLegacyFlowcueCardOverlaysInTasks = repairLegacyFlowcueCardOverlaysInTasks;
    window.__flowcueTestHooks.getAllSubtitlePresetNames = getAllSubtitlePresetNames;
    window.__flowcueTestHooks.applySubtitlePresetToTaskRow = applySubtitlePresetToTaskRow;
    window.__flowcueTestHooks.buildBalancedRandomSubtitleAssignments = buildBalancedRandomSubtitleAssignments;
    window.__flowcueTestHooks.loadSubtitlePresetCombos = loadSubtitlePresetCombos;
    window.__flowcueTestHooks.saveSubtitlePresetCombo = saveSubtitlePresetCombo;
    window.__flowcueTestHooks.renameSubtitlePresetCombo = renameSubtitlePresetCombo;
    window.__flowcueTestHooks.deleteSubtitlePresetCombo = deleteSubtitlePresetCombo;
    window.__flowcueTestHooks.getActiveSubtitlePresetCombo = getActiveSubtitlePresetCombo;
    window.__flowcueTestHooks.setActiveSubtitlePresetCombo = setActiveSubtitlePresetCombo;
    window.__flowcueTestHooks.getCheckedReelsTaskIndices = getCheckedReelsTaskIndices;
    window.__flowcueTestHooks.getCheckedReelsTaskSource = getCheckedReelsTaskSource;
    window.__flowcueTestHooks.applyRandomSubtitleComboToCheckedTasks = applyRandomSubtitleComboToCheckedTasks;
    window.__flowcueTestHooks.openRandomSubtitleAssignModal = openRandomSubtitleAssignModal;
    window.__flowcueTestHooks.trimLeadingSubtitlesForTask = trimLeadingSubtitlesForTask;
    window.__flowcueTestHooks.restoreLeadingSubtitlesForTask = restoreLeadingSubtitlesForTask;
    window.__flowcueTestHooks.restoreAllTrimmedSubtitles = restoreAllTrimmedSubtitles;
    window.__flowcueTestHooks.getAutoConfigureContext = getAutoConfigureContext;
    window.__flowcueTestHooks.applyAutoConfigurePlans = applyAutoConfigurePlans;
    window.__flowcueTestHooks.computeRecommendedReelsExportProfile = computeRecommendedReelsExportProfile;
    window.__flowcueTestHooks.applyRecommendedReelsExportProfile = applyRecommendedReelsExportProfile;
    window.__flowcueTestHooks.ensureHardwareExportOptimization = ensureHardwareExportOptimization;

    // ═══════════════════════════════════════════════════════════════════════
    // 初始化与 DOM 动态监听
    // ═══════════════════════════════════════════════════════════════════════
    let _isRunningEnhancements = false;
    function initAllEnhancements() {
        if (_isRunningEnhancements) return;
        _isRunningEnhancements = true;
        const steps = [
            ['ensureAllRangeSlidersHaveNumberInput', () => ensureAllRangeSlidersHaveNumberInput(document)],
            ['updateUnder3MinCheckboxUI', () => updateUnder3MinCheckboxUI()],
            ['installUnder3MinSpeedScalingOverride', () => installUnder3MinSpeedScalingOverride()],
            ['installOverlayPresetUpdateFix', () => installOverlayPresetUpdateFix()],
            ['installSubtitlePresetExportImportFix', () => installSubtitlePresetExportImportFix()],
            ['installStyleScopeEnhancements', () => installStyleScopeEnhancements()],
            ['hookBatchTableRender', () => hookBatchTableRender()],
            ['enhanceBatchTablePresetColumns', () => enhanceBatchTablePresetColumns()],
            ['ensureQuickSubtitleAlignButton', () => ensureQuickSubtitleAlignButton()],
            ['bindBatchTableAlignGuard', () => bindBatchTableAlignGuard()],
            ['applyReelsSlimMode', () => applyReelsSlimMode()],
            ['syncSavedAlignLanguageUI', () => syncSavedAlignLanguageUI()],
            ['ensureExportTitlesAndPresetsButtons', () => ensureExportTitlesAndPresetsButtons()],
            ['ensureRandomSubtitleAssignButtons', () => ensureRandomSubtitleAssignButtons()],
            ['ensureHardwareExportOptimization', () => ensureHardwareExportOptimization()],
            ['repairLegacyFlowcueCardOverlaysInTasks', () => repairLegacyFlowcueCardOverlaysInTasks()],
            ['installVisualReviewHooks', () => installVisualReviewHooks()],
            ['initPreviewTogglePersistence', () => initPreviewTogglePersistence()],
            ['installPreviewV2MediaFallbackHook', () => installPreviewV2MediaFallbackHook()],
            ['schedulePresetBackupToDisk', () => schedulePresetBackupToDisk()],
        ];
        try {
            for (const [stepName, fn] of steps) {
                try {
                    fn();
                } catch (err) {
                    console.warn(`[FlowCue] initAllEnhancements(${stepName}) error:`, err);
                }
            }
        } finally {
            _isRunningEnhancements = false;
        }
    }

    // ═══════════════════════════════════════════════════════════════════════════
    // 持久化预览/导出底部三项开关：字幕(关闭=导出不带) / 循环 / 覆层(预览)
    // 同时兼容 V1 (#reels-subtitle-toggle / #reels-preview-loop) 与 V2 ([data-role="subs|loop|overlays"])
    // ═══════════════════════════════════════════════════════════════════════════
    const FLOWCUE_PREVIEW_TOGGLE_SPECS = [
        {
            role: 'subs',
            storageKey: 'flowcue_reels_pref_subs',
            selectors: ['#reels-subtitle-toggle', '[data-role="subs"]'],
            applySideEffects: (checked, fromUser) => {
                // 静默恢复时避免触发 reelsOnSubtitleToggleChange 内的重复 toast / alert
                if (fromUser && typeof window.reelsOnSubtitleToggleChange === 'function') {
                    // V1/V2 自身监听器已处理触发源，仅同步渲染即可
                } else if (typeof window.reelsUpdatePreview === 'function') {
                    try { window.reelsUpdatePreview(); } catch (_) {}
                }
                if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.render === 'function') {
                    try { window.ReelsPreviewV2.render(); } catch (_) {}
                }
            },
        },
        {
            role: 'loop',
            storageKey: 'flowcue_reels_pref_loop',
            selectors: ['#reels-preview-loop', '[data-role="loop"]'],
            applySideEffects: (_checked, _fromUser, v2El) => {
                if (typeof window.reelsOnPreviewLoopModeChange === 'function') {
                    try { window.reelsOnPreviewLoopModeChange(); } catch (_) {}
                }
                // 触发 V2 syncLoopFlags，刷新所有 <video>/<audio>.loop（受 _syncingPreviewToggles 保护不会死循环）
                if (v2El) {
                    try { v2El.dispatchEvent(new Event('change', { bubbles: false })); } catch (_) {}
                }
            },
        },
        {
            role: 'overlays',
            storageKey: 'flowcue_reels_pref_overlays',
            selectors: ['[data-role="overlays"]'],
            applySideEffects: () => {
                if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.render === 'function') {
                    try { window.ReelsPreviewV2.render(); } catch (_) {}
                }
            },
        },
    ];

    let _syncingPreviewToggles = false;
    let _previewV2ToggleHooked = false;
    let _previewTogglePagehideHooked = false;

    function _readSavedPreviewToggle(storageKey) {
        try {
            const raw = localStorage.getItem(storageKey);
            if (raw === '0' || raw === 'false') return false;
            if (raw === '1' || raw === 'true') return true;
        } catch (_) {}
        return null;
    }

    function _writeSavedPreviewToggle(storageKey, checked) {
        try {
            localStorage.setItem(storageKey, checked ? '1' : '0');
        } catch (_) {}
        try {
            schedulePresetBackupToDisk(80);
        } catch (_) {}
    }

    function _queryPreviewToggleElements(spec) {
        const list = [];
        for (const sel of spec.selectors) {
            try {
                document.querySelectorAll(sel).forEach((el) => {
                    if (el && el.tagName === 'INPUT' && el.type === 'checkbox' && !list.includes(el)) {
                        list.push(el);
                    }
                });
            } catch (_) {}
        }
        return list;
    }

    function _applyPreviewToggleValue(spec, targetVal, { persist = false, sourceEl = null, forceSideEffects = false } = {}) {
        const val = !!targetVal;
        if (persist) {
            _writeSavedPreviewToggle(spec.storageKey, val);
        }
        const els = _queryPreviewToggleElements(spec);
        let changedAny = false;
        let v2El = null;
        _syncingPreviewToggles = true;
        try {
            for (const el of els) {
                if (el.getAttribute && el.getAttribute('data-role') === spec.role) {
                    v2El = el;
                }
                if (el.checked !== val) {
                    el.checked = val;
                    changedAny = true;
                }
            }
            if ((changedAny || forceSideEffects) && typeof spec.applySideEffects === 'function') {
                spec.applySideEffects(val, !!sourceEl, (v2El && v2El !== sourceEl) ? v2El : null);
            }
        } finally {
            _syncingPreviewToggles = false;
        }
        return changedAny;
    }

    function initPreviewTogglePersistence() {
        for (const spec of FLOWCUE_PREVIEW_TOGGLE_SPECS) {
            const saved = _readSavedPreviewToggle(spec.storageKey);
            const els = _queryPreviewToggleElements(spec);
            let needApply = false;
            for (const el of els) {
                if (el.dataset.flowcueToggleBound !== spec.role) {
                    el.dataset.flowcueToggleBound = spec.role;
                    el.addEventListener('change', () => {
                        if (_syncingPreviewToggles) return;
                        _applyPreviewToggleValue(spec, !!el.checked, {
                            persist: true,
                            sourceEl: el,
                            forceSideEffects: true,
                        });
                    });
                    if (saved !== null && el.checked !== saved) {
                        needApply = true;
                    }
                } else if (saved !== null && el.checked !== saved) {
                    // 防止 VideoKit 启动时 setCheck('reels-preview-loop', ...) 或任务切换静默覆写用户偏好
                    needApply = true;
                }
            }
            if (needApply && saved !== null) {
                _applyPreviewToggleValue(spec, saved, { persist: false, forceSideEffects: true });
            }
        }

        // 钩住 ReelsPreviewV2.open / resetForTaskSwitch，切任务或重开预览后立即重新套用已保存开关
        if (!_previewV2ToggleHooked && window.ReelsPreviewV2) {
            _previewV2ToggleHooked = true;
            for (const methodName of ['open', 'resetForTaskSwitch']) {
                const orig = window.ReelsPreviewV2[methodName];
                if (typeof orig === 'function' && !orig.__flowcueToggleWrapped) {
                    const wrapped = function (...args) {
                        const res = orig.apply(this, args);
                        try { initPreviewTogglePersistence(); } catch (_) {}
                        return res;
                    };
                    wrapped.__flowcueToggleWrapped = true;
                    window.ReelsPreviewV2[methodName] = wrapped;
                }
            }
        }

        // 关闭窗口前兜底触发一次立即同步备份，避免 80ms 防抖未落盘
        if (!_previewTogglePagehideHooked) {
            _previewTogglePagehideHooked = true;
            window.addEventListener('pagehide', () => {
                try {
                    const snapshot = {};
                    for (const spec of FLOWCUE_PREVIEW_TOGGLE_SPECS) {
                        const v = localStorage.getItem(spec.storageKey);
                        if (v === '0' || v === '1') snapshot[spec.storageKey] = v;
                    }
                    if (Object.keys(snapshot).length > 0 && CTRL_PORT > 0) {
                        fetch(`http://127.0.0.1:${CTRL_PORT}/backup-presets`, {
                            method: 'POST',
                            headers: buildCtrlHeaders(),
                            body: JSON.stringify({ entries: snapshot }),
                            keepalive: true,
                        }).catch(() => {});
                    }
                } catch (_) {}
            });
        }
    }

    window.flowcueGetPreviewTogglePrefs = function () {
        const out = {};
        for (const spec of FLOWCUE_PREVIEW_TOGGLE_SPECS) {
            out[spec.role] = _readSavedPreviewToggle(spec.storageKey);
        }
        return out;
    };
    window.flowcueSetPreviewTogglePref = function (role, checked) {
        const spec = FLOWCUE_PREVIEW_TOGGLE_SPECS.find((s) => s.role === role);
        if (!spec) return false;
        _applyPreviewToggleValue(spec, !!checked, { persist: true, forceSideEffects: true });
        return true;
    };

    // ═══════════════════════════════════════════════════════════════════════════
    // ReelsPreviewV2 媒体流自动兜底：若 local-media:// 因并发寻址失败导致黑屏，
    // 自动切换至本地回环认证 HTTP 206 Range 通道 (/__flowcue_media__) 恢复播放预览
    // ═══════════════════════════════════════════════════════════════════════════
    function _decodeMediaUrlToNativePath(raw) {
        const s = String(raw || '').trim();
        if (!s) return '';
        if (/^(?:local-media|file):\/\//i.test(s)) {
            let p = s.replace(/^(?:local-media|file):\/\//i, '').split('?')[0].split('#')[0];
            try { p = decodeURIComponent(p); } catch (_) {}
            if (/^\/[A-Za-z]:/.test(p)) p = p.slice(1);
            return p;
        }
        return s;
    }

    function buildHttpFallbackMediaUrl(rawPath) {
        const nativePath = _decodeMediaUrlToNativePath(rawPath);
        if (!nativePath || /^https?:\/\//i.test(nativePath)) return nativePath;
        const tokPart = CTRL_TOKEN ? `&token=${encodeURIComponent(CTRL_TOKEN)}` : '';
        return `http://127.0.0.1:${VITE_PORT}/__flowcue_media__?path=${encodeURIComponent(nativePath)}${tokPart}&r=${Date.now()}`;
    }

    function installPreviewV2MediaFallbackHook() {
        const roles = ['bg-video', 'content-video', 'hook-video', 'cover-video'];
        for (const role of roles) {
            const el = document.querySelector(`[data-role="${role}"]`);
            if (!el || !el.dataset || el.dataset.flowcueMediaFallbackBound === '1') continue;
            el.dataset.flowcueMediaFallbackBound = '1';

            el.addEventListener('error', () => {
                try {
                    const curSrc = String(el.currentSrc || (el.getAttribute ? el.getAttribute('src') : '') || el.src || '').trim();
                    if (!curSrc || curSrc.includes('/__flowcue_media__')) return;
                    let nativePath = _decodeMediaUrlToNativePath(curSrc);
                    if (!nativePath && role === 'bg-video') {
                        const st = window._reelsState;
                        const t = (st && Array.isArray(st.tasks) && st.selectedIdx >= 0) ? st.tasks[st.selectedIdx] : null;
                        nativePath = String(t?.bgPath || t?.videoPath || '').trim();
                    }
                    if (!nativePath) return;
                    if (window.electronAPI && typeof window.electronAPI.fileExists === 'function') {
                        if (!window.electronAPI.fileExists(nativePath)) return;
                    }
                    const retryKey = `${role}:${nativePath}`;
                    if (el._flowcueFallbackRetryKey === retryKey) return;
                    el._flowcueFallbackRetryKey = retryKey;
                    const fallbackUrl = buildHttpFallbackMediaUrl(nativePath);
                    console.warn(`[FlowCue] ${role} local-media 加载失败，已自动切换至本地 HTTP Range 通道恢复预览:`, nativePath);
                    el.src = fallbackUrl;
                    if (typeof el.load === 'function') el.load();
                } catch (err) {
                    console.warn('[FlowCue] media fallback error:', err);
                }
            });

            const onHealthy = () => {
                try {
                    el._flowcueFallbackRetryKey = '';
                    const titleEl = document.querySelector('[data-role="title"]');
                    if (titleEl && String(titleEl.textContent || '').includes('视频无法读取')) {
                        const st = window._reelsState;
                        const t = (st && Array.isArray(st.tasks) && st.selectedIdx >= 0) ? st.tasks[st.selectedIdx] : null;
                        if (t && t.fileName) {
                            titleEl.textContent = `独立预览 - ${t.fileName}`;
                        }
                    }
                } catch (_) {}
            };
            el.addEventListener('loadeddata', onHealthy);
            el.addEventListener('canplay', onHealthy);
        }
    }

    window.flowcueBuildHttpFallbackMediaUrl = buildHttpFallbackMediaUrl;
    window.flowcueInstallPreviewV2MediaFallbackHook = installPreviewV2MediaFallbackHook;

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initAllEnhancements);
    } else {
        initAllEnhancements();
    }

    // 持续监听动态面板（如覆层面板 ReelsOverlayPanel、批量表格弹窗、保存预设弹窗），防抖避免递归
    let _observerTimer = null;
    const observer = new MutationObserver((mutations) => {
        if (_isRunningEnhancements) return;
        let shouldScan = false;
        for (const m of mutations) {
            if (m.target && (m.target.tagName === 'DATALIST' || String(m.target.id || '').startsWith('flowcue-'))) {
                continue;
            }
            if (m.addedNodes && m.addedNodes.length > 0) {
                shouldScan = true;
                break;
            }
        }
        if (shouldScan) {
            if (_observerTimer) clearTimeout(_observerTimer);
            _observerTimer = setTimeout(() => {
                _observerTimer = null;
                initAllEnhancements();
            }, 140);
        }
    });
    if (document.body) {
        observer.observe(document.body, { childList: true, subtree: true });
    } else {
        window.addEventListener('DOMContentLoaded', () => {
            observer.observe(document.body, { childList: true, subtree: true });
        });
    }

    setInterval(initAllEnhancements, 2000);
    console.log('[FlowCue] 批量Reels 增强补丁已激活 (键盘焦点修复 / 全参数滚轮微调 / 2分58秒自动变速同步字幕 / 批量表格预设复制粘贴 / 预设双备份)');
})();
