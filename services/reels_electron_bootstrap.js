/**
 * reels_electron_bootstrap.js
 * FlowCue 批量Reels 宿主引导层（零侵入加载 D:\Antigravity\videokit）
 *
 * 作用：
 * 1. 固定 userData 到 %APPDATA%\videokit 并启动双保险预设同步备份（%APPDATA%\FlowCue\reels-presets-backup），保证更新软件绝不丢失字幕/覆层预设
 * 2. 启动本地静态资源服务（映射 VideoKit/src 目录），固定默认端口确保 localStorage Origin 永不改变
 * 3. 在主窗口加载完成后自动切入「🎬 批量Reels」工作台并注入 reels_flowcue_enhancements.js 增强补丁
 * 4. 提供本地控制端口 (FLOWCUE_CTRL_PORT) 及毫秒级 UDP 焦点通知，供 FlowCue (PyQt6) 激活 Win32 键盘输入焦点、
 *    单条/批量推送已合并成片+SRT+逐词时间戳、以及同步 API Keys。
 */

const electron = require('electron');
const { app } = electron;
const crypto = require('crypto');
const http = require('http');
const dgram = require('dgram');
const fs = require('fs');
const path = require('path');

// 0-A. 解除后台标签页渲染降频并开启 Intel 核显/GPU 硬件视频编解码加速（必须在 app.whenReady 前调用）
try {
    if (app && app.commandLine && typeof app.commandLine.appendSwitch === 'function') {
        app.commandLine.appendSwitch('disable-renderer-backgrounding');
        app.commandLine.appendSwitch('disable-background-timer-throttling');
        app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');
        app.commandLine.appendSwitch('ignore-gpu-blocklist');
        app.commandLine.appendSwitch('enable-accelerated-video-decode');
        app.commandLine.appendSwitch('enable-accelerated-video-encode');
        app.commandLine.appendSwitch('enable-gpu-rasterization');
        app.commandLine.appendSwitch('enable-zero-copy');
    }
} catch (e) {
    console.warn('[FlowCue-Reels] Electron GPU/anti-throttle flags warning:', e.message);
}

function safeExistsSync(p) {
    try {
        return Boolean(p) && fs.existsSync(p);
    } catch (_) {
        return false;
    }
}

function resolveDefaultVideokitRoot() {
    if (process.env.VIDEOKIT_ROOT && safeExistsSync(process.env.VIDEOKIT_ROOT)) {
        return process.env.VIDEOKIT_ROOT;
    }
    const localAppData = process.env.LOCALAPPDATA || path.join(app.getPath('home'), 'AppData', 'Local');
    const roamingAppData = process.env.APPDATA || path.join(app.getPath('home'), 'AppData', 'Roaming');
    const cands = [
        path.join(localAppData, 'FlowCue', 'runtime', 'videokit'),
        path.join(localAppData, 'FlowCue', 'runtime', 'videokit', 'videokit'),
        path.join(localAppData, 'FlowCue', 'runtime', 'FlowCue-VideoKit-Runtime-win64'),
        path.join(localAppData, 'FlowCue', 'videokit'),
        path.join(roamingAppData, 'FlowCue', 'runtime', 'videokit'),
        path.join(roamingAppData, 'FlowCue', 'videokit'),
        process.cwd(),
    ];
    for (const c of cands) {
        if (safeExistsSync(path.join(c, 'src', 'index.html'))) {
            return c;
        }
    }
    return path.join(localAppData, 'FlowCue', 'runtime', 'videokit');
}

const VIDEOKIT_ROOT = resolveDefaultVideokitRoot();
const VIDEOKIT_SRC = path.join(VIDEOKIT_ROOT, 'src');

// 确保 FlowCue 传入的 FFMPEG_PATH / FFPROBE_PATH 或 runtime/ffmpeg/bin 优先注入到 PATH
(function ensureRuntimeFfmpegInPath() {
    try {
        const localAppData = process.env.LOCALAPPDATA || path.join(app.getPath('home'), 'AppData', 'Local');
        const runtimeFfmpegBin = path.join(localAppData, 'FlowCue', 'runtime', 'ffmpeg', 'bin');
        if (!process.env.FFMPEG_PATH && fs.existsSync(path.join(runtimeFfmpegBin, 'ffmpeg.exe'))) {
            process.env.FFMPEG_PATH = path.join(runtimeFfmpegBin, 'ffmpeg.exe');
        }
        if (!process.env.FFPROBE_PATH && fs.existsSync(path.join(runtimeFfmpegBin, 'ffprobe.exe'))) {
            process.env.FFPROBE_PATH = path.join(runtimeFfmpegBin, 'ffprobe.exe');
        }
        if (process.env.FFMPEG_PATH && fs.existsSync(process.env.FFMPEG_PATH)) {
            const binDir = path.dirname(process.env.FFMPEG_PATH);
            if (!(process.env.PATH || '').includes(binDir)) {
                process.env.PATH = `${binDir}${path.delimiter}${process.env.PATH || ''}`;
            }
        }
    } catch (e) {
        console.warn('[FlowCue-Reels] ensureRuntimeFfmpegInPath warning:', e.message);
    }
})();
const VITE_PORT = Number(process.env.VITE_PORT) || 5179;
const CTRL_PORT = Number(process.env.FLOWCUE_CTRL_PORT) || 5180;
const CTRL_TOKEN = String(process.env.FLOWCUE_CTRL_TOKEN || '').trim() || crypto.randomBytes(24).toString('hex');
const PY_FOCUS_UDP_PORT = Number(process.env.FLOWCUE_FOCUS_UDP_PORT) || 0;
const ALLOWED_RENDERER_ORIGINS = new Set([
    `http://127.0.0.1:${VITE_PORT}`,
    `http://localhost:${VITE_PORT}`,
]);
const ALLOWED_VR_FILE_EXTS = new Set([
    '.mp4', '.mov', '.mkv', '.webm', '.avi', '.m4v', '.flv', '.wmv', '.ts',
    '.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.tif', '.tiff',
    '.mp3', '.wav', '.m4a', '.aac', '.ogg', '.flac',
    '.srt', '.ass', '.vtt', '.lrc', '.txt', '.json',
]);

function isPathInsideRoot(candidatePath, rootDir) {
    try {
        const resolvedCandidate = fs.existsSync(candidatePath)
            ? fs.realpathSync(candidatePath)
            : path.resolve(candidatePath);
        const resolvedRoot = fs.existsSync(rootDir)
            ? fs.realpathSync(rootDir)
            : path.resolve(rootDir);
        const normCand = process.platform === 'win32' ? resolvedCandidate.toLowerCase() : resolvedCandidate;
        const normRoot = process.platform === 'win32' ? resolvedRoot.toLowerCase() : resolvedRoot;
        const rootPrefix = normRoot.endsWith(path.sep) ? normRoot : normRoot + path.sep;
        return normCand === normRoot || normCand.startsWith(rootPrefix);
    } catch (_) {
        return false;
    }
}

function isLoopbackHostHeader(req) {
    const rawHost = String(req?.headers?.host || '').trim().toLowerCase();
    if (!rawHost) return true;
    if (rawHost.startsWith('[::1]')) {
        const rest = rawHost.slice(5);
        return rest === '' || /^:\d+$/.test(rest);
    }
    const hostOnly = rawHost.split(':', 1)[0];
    return hostOnly === '127.0.0.1' || hostOnly === 'localhost';
}

function getAllowedCorsOrigin(req) {
    const origin = String(req?.headers?.origin || '').trim();
    return ALLOWED_RENDERER_ORIGINS.has(origin) ? origin : '';
}

function isValidCtrlToken(req) {
    const provided = String(req?.headers?.['x-flowcue-ctrl-token'] || '');
    if (!provided || !CTRL_TOKEN) return false;
    const a = Buffer.from(provided, 'utf8');
    const b = Buffer.from(CTRL_TOKEN, 'utf8');
    if (a.length !== b.length) return false;
    return crypto.timingSafeEqual(a, b);
}
const WORKBENCH_MODE = (process.env.FLOWCUE_WORKBENCH_MODE || 'batch-reels').trim();
const ENHANCEMENTS_JS_PATH = path.join(__dirname, 'reels_flowcue_enhancements.js');
// FlowCue 后台预热/嵌入前隐藏：主窗口创建后（显示前）立即移到屏幕外并隐藏任务栏按钮，嵌入 PyQt 后才真正可见，杜绝窗口外露浮动
const HIDE_UNTIL_EMBED = process.env.FLOWCUE_HIDE_UNTIL_EMBED === '1';
const OFFSCREEN_POS = -32000;
const BOOT_T0 = Date.now();
function bootElapsed() { return `${Date.now() - BOOT_T0}ms`; }

process.env.VITE_PORT = String(VITE_PORT);
// 禁用 main.js 开发态 fs.watch 自动重启
global._isWatching = true;

// ═══════════════════════════════════════════════════════════════════════════
// 0. 强制固定 userData 路径到 %APPDATA%\videokit + 字幕/覆层预设多路合并与永久备份
// ═══════════════════════════════════════════════════════════════════════════
const appDataDir = app.getPath('appData');
const videokitUserData = WORKBENCH_MODE === 'visual-review'
    ? path.join(appDataDir, 'videokit-visual-review')
    : path.join(appDataDir, 'videokit');
const electronLegacyUserData = path.join(appDataDir, 'Electron');
const flowcueBackupDir = path.join(appDataDir, 'FlowCue', 'reels-presets-backup');

try {
    app.setName(WORKBENCH_MODE === 'visual-review' ? 'videokit-visual-review' : 'videokit');
    app.setPath('userData', videokitUserData);
} catch (e) {
    console.warn('[FlowCue-Reels] setPath userData warning:', e.message);
}

const PRESET_FILE_PRIMARY = path.join(videokitUserData, 'videokit-presets', 'local-storage-presets.json');
const PRESET_FILE_LEGACY  = path.join(electronLegacyUserData, 'videokit-presets', 'local-storage-presets.json');
const PRESET_FILE_BACKUP  = path.join(flowcueBackupDir, 'local-storage-presets.json');

const PRESET_DICT_KEYS = [
    'reels_style_presets',
    'reels_overlay_presets',
    'reels_overlay_group_presets',
    'reels_multi_export_presets',
    'reels_export_presets',
    'reels_batch_custom_presets',
    'reels_custom_fonts',
];

const LATEST_VALUE_KEYS = [
    'reels_default_subtitle_preset',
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

const NESTED_SUBTITLE_PRESET_KEY = 'reels_subtitle_presets';
const PRESET_KEYS = [NESTED_SUBTITLE_PRESET_KEY, ...PRESET_DICT_KEYS, ...LATEST_VALUE_KEYS];

function readPresetSnapshotFile(filePath) {
    try {
        if (!fs.existsSync(filePath)) return {};
        const parsed = JSON.parse(fs.readFileSync(filePath, 'utf8'));
        const hasEntries = parsed && typeof parsed.entries === 'object' && parsed.entries;
        const hasValues = parsed && typeof parsed.values === 'object' && parsed.values;
        if (hasEntries && hasValues) {
            return mergePresetEntries([parsed.entries, parsed.values]);
        }
        if (hasValues) return parsed.values;
        if (hasEntries) return parsed.entries;
        return {};
    } catch (_) {
        return {};
    }
}

function pickNewerPresetItem(existingItem, incomingItem) {
    if (existingItem === undefined) return incomingItem;
    if (incomingItem === undefined) return existingItem;
    if (existingItem && incomingItem && typeof existingItem === 'object' && typeof incomingItem === 'object' && !Array.isArray(existingItem) && !Array.isArray(incomingItem)) {
        const oldMod = !!(existingItem.meta && existingItem.meta.userModified);
        const newMod = !!(incomingItem.meta && incomingItem.meta.userModified);
        const tOld = existingItem.updatedAt ? Date.parse(existingItem.updatedAt) : 0;
        const tNew = incomingItem.updatedAt ? Date.parse(incomingItem.updatedAt) : 0;
        if (Number.isFinite(tOld) && Number.isFinite(tNew) && tOld > 0 && tNew > 0 && tOld !== tNew) {
            return tNew >= tOld ? incomingItem : existingItem;
        }
        if (oldMod && !newMod) return existingItem;
        if (newMod && !oldMod) return incomingItem;
    } else if (existingItem && typeof existingItem === 'object' && !Array.isArray(existingItem) && Array.isArray(incomingItem)) {
        // 已升级并带 updatedAt/meta 的预设对象优先生效，防止被旧纯数组覆盖
        if (existingItem.updatedAt || existingItem.meta) return existingItem;
    }
    return incomingItem;
}

const FORBIDDEN_PROTO_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function mergePresetEntries(entriesList) {
    const mergedEntries = Object.create(null);
    // 专门深度合并 VideoKit「T 字幕 → 全样式预设」(reels_subtitle_presets: { default, presets, presetGroups })
    {
        let mergedSub = null;
        for (const entries of entriesList) {
            const rawStr = entries?.[NESTED_SUBTITLE_PRESET_KEY];
            if (typeof rawStr !== 'string' || !rawStr.trim()) continue;
            try {
                const parsed = JSON.parse(rawStr);
                if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) continue;
                if (!mergedSub) {
                    mergedSub = {
                        default: (parsed.default && typeof parsed.default === 'object') ? { ...parsed.default } : {},
                        presets: {},
                        presetGroups: {},
                    };
                } else if (parsed.default && typeof parsed.default === 'object' && Object.keys(parsed.default).length > 0) {
                    mergedSub.default = { ...mergedSub.default, ...parsed.default };
                }
                if (parsed.presets && typeof parsed.presets === 'object' && !Array.isArray(parsed.presets)) {
                    for (const [pName, pVal] of Object.entries(parsed.presets)) {
                        if (FORBIDDEN_PROTO_KEYS.has(pName)) continue;
                        mergedSub.presets[pName] = pickNewerPresetItem(mergedSub.presets[pName], pVal);
                    }
                }
                if (parsed.presetGroups && typeof parsed.presetGroups === 'object' && !Array.isArray(parsed.presetGroups)) {
                    for (const [gName, gVal] of Object.entries(parsed.presetGroups)) {
                        if (FORBIDDEN_PROTO_KEYS.has(gName)) continue;
                        mergedSub.presetGroups[gName] = gVal;
                    }
                }
            } catch (_) {}
        }
        if (mergedSub) {
            mergedEntries[NESTED_SUBTITLE_PRESET_KEY] = JSON.stringify(mergedSub);
        }
    }
    for (const key of PRESET_DICT_KEYS) {
        let combinedObj = Object.create(null);
        let hasAny = false;
        for (const entries of entriesList) {
            const rawStr = entries?.[key];
            if (typeof rawStr !== 'string' || !rawStr.trim()) continue;
            try {
                const parsed = JSON.parse(rawStr);
                if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                    for (const [pName, pVal] of Object.entries(parsed)) {
                        if (FORBIDDEN_PROTO_KEYS.has(pName)) continue;
                        combinedObj[pName] = pickNewerPresetItem(combinedObj[pName], pVal);
                    }
                    hasAny = true;
                } else if (Array.isArray(parsed) && parsed.length > 0) {
                    combinedObj = parsed;
                    hasAny = true;
                }
            } catch (_) {}
        }
        if (hasAny) {
            mergedEntries[key] = JSON.stringify(combinedObj);
        }
    }
    // 标量配置与批量任务快照（如字幕对齐语言 reels_align_language、批量任务自动存档 reels_batch_config_autosave）：
    // 按 entriesList 顺序取最新一次有效写入的值
    for (const key of LATEST_VALUE_KEYS) {
        for (const entries of entriesList) {
            if (!entries || typeof entries !== 'object') continue;
            if (Object.prototype.hasOwnProperty.call(entries, key)) {
                const rawStr = entries[key];
                if (typeof rawStr === 'string' && rawStr.length > 0) {
                    mergedEntries[key] = rawStr;
                }
            }
        }
    }
    // 其余所有键（字幕预设 reels_subtitle_presets、水印预设 reels_watermark_presets / reels_watermarks、
    // 卡片模板、画笔、封面预设等）原样保留：按 entriesList 顺序取最后一次有效值（越靠后越新）。
    // 旧版本只保留上面白名单中的键，重写预设文件时会把字幕预设、水印预设等全部丢掉 —— 这是预设丢失的根因。
    const handled = new Set([NESTED_SUBTITLE_PRESET_KEY, ...PRESET_DICT_KEYS, ...LATEST_VALUE_KEYS]);
    for (const entries of entriesList) {
        if (!entries || typeof entries !== 'object') continue;
        for (const [key, rawStr] of Object.entries(entries)) {
            if (handled.has(key) || FORBIDDEN_PROTO_KEYS.has(key)) continue;
            if (typeof key !== 'string' || key.length > 200) continue;
            if (typeof rawStr === 'string' && rawStr.length > 0) mergedEntries[key] = rawStr;
        }
    }
    return { ...mergedEntries };
}

function pickDictKeys(entries) {
    const out = {};
    if (!entries || typeof entries !== 'object') return out;
    if (typeof entries[NESTED_SUBTITLE_PRESET_KEY] === 'string' && entries[NESTED_SUBTITLE_PRESET_KEY]) {
        out[NESTED_SUBTITLE_PRESET_KEY] = entries[NESTED_SUBTITLE_PRESET_KEY];
    }
    for (const key of PRESET_DICT_KEYS) {
        if (typeof entries[key] === 'string' && entries[key]) out[key] = entries[key];
    }
    return out;
}

function syncAndBackupPresetFiles(extraEntries = null) {
    try {
        const eLegacy  = readPresetSnapshotFile(PRESET_FILE_LEGACY);
        const eBackup  = readPresetSnapshotFile(PRESET_FILE_BACKUP);
        // VideoKit 允许用户自定义缓存目录（main.js 会把 userData 改到该目录），那里同样有一份预设快照
        let eUserData = {};
        try {
            const udFile = path.join(app.getPath('userData'), 'videokit-presets', 'local-storage-presets.json');
            if (path.resolve(udFile).toLowerCase() !== path.resolve(PRESET_FILE_PRIMARY).toLowerCase()) {
                eUserData = readPresetSnapshotFile(udFile);
            }
        } catch (_) {}
        const ePrimary = readPresetSnapshotFile(PRESET_FILE_PRIMARY);
        const list = [eLegacy, eBackup, eUserData, ePrimary];
        if (extraEntries && typeof extraEntries === 'object') {
            list.push(extraEntries);
        }
        const merged = mergePresetEntries(list);
        if (Object.keys(merged).length === 0) return merged;

        const payload = JSON.stringify({
            version: 1,
            updatedAt: new Date().toISOString(),
            entries: merged,
            values: merged,
        }, null, 2);

        for (const targetFile of [PRESET_FILE_PRIMARY, PRESET_FILE_BACKUP]) {
            const dir = path.dirname(targetFile);
            if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
            fs.writeFileSync(targetFile, payload, 'utf8');
        }
        writeDailyPresetSnapshot(payload);
        return merged;
    } catch (e) {
        console.warn('[FlowCue-Reels] syncAndBackupPresetFiles warning:', e.message);
        return {};
    }
}

// 每天保留一份预设快照（最近 14 天），即使出现意外覆盖也能找回字幕 / 水印 / 覆层等预设
function writeDailyPresetSnapshot(payload) {
    try {
        const dir = path.join(flowcueBackupDir, 'daily');
        if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
        const d = new Date();
        const stamp = `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}${String(d.getDate()).padStart(2, '0')}`;
        fs.writeFileSync(path.join(dir, `local-storage-presets.${stamp}.json`), payload, 'utf8');
        const files = fs.readdirSync(dir).filter(f => /^local-storage-presets\.\d{8}\.json$/.test(f)).sort();
        while (files.length > 14) {
            try { fs.unlinkSync(path.join(dir, files.shift())); } catch (_) { break; }
        }
    } catch (_) {}
}

// 启动时立即合并同步一次预设文件（结果缓存供首次页面激活直接复用，避免重复读写磁盘）
let _startupMergedPresets = syncAndBackupPresetFiles();

let capturedMainWindow = null;
// rendererReady: 已拿到主窗口 HWND，可供 PyQt 嵌入；pageActivated: 页面脚本加载完成且已切入工作台，可安全注入任务
let rendererReady = false;
let pageActivated = false;
let activationPromise = null;
let activationLoadSeq = -1;
let pageLoadSeq = 0;
const pendingTasks = [];
const udpClient = dgram.createSocket('udp4');

// 增强补丁脚本缓存：仅在文件 mtime 变化时重新读取（避免每次激活都读 80KB 文件）
let _enhancementsCache = { mtimeMs: -1, code: '' };
function getEnhancementsCode() {
    try {
        const st = fs.statSync(ENHANCEMENTS_JS_PATH);
        if (st.mtimeMs !== _enhancementsCache.mtimeMs) {
            _enhancementsCache = { mtimeMs: st.mtimeMs, code: fs.readFileSync(ENHANCEMENTS_JS_PATH, 'utf8') };
        }
    } catch (e) {
        console.warn('[FlowCue-Reels] Failed to read enhancements JS:', e.message);
    }
    return _enhancementsCache.code;
}

function notifyPythonFocusHwnd() {
    if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
        try {
            capturedMainWindow.focus();
            capturedMainWindow.webContents.focus();
        } catch (_) {}
    }
    if (PY_FOCUS_UDP_PORT > 0) {
        const msg = Buffer.from('FOCUS');
        udpClient.send(msg, 0, msg.length, PY_FOCUS_UDP_PORT, '127.0.0.1', () => {});
    }
}

const MIME_MAP = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'application/javascript; charset=utf-8',
    '.mjs': 'application/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
    '.svg': 'image/svg+xml',
    '.ico': 'image/x-icon',
    '.ttf': 'font/ttf',
    '.otf': 'font/otf',
    '.woff': 'font/woff',
    '.woff2': 'font/woff2',
    '.mp4': 'video/mp4',
    '.webm': 'video/webm',
    '.mp3': 'audio/mpeg',
    '.wav': 'audio/wav',
};

// 1. 启动静态 HTTP 服务供 Electron 主窗口加载 VideoKit/src
const staticServer = http.createServer((req, res) => {
    try {
        if (!isLoopbackHostHeader(req)) {
            res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8' });
            res.end('Forbidden Host');
            return;
        }
        const parsedUrl = new URL(req.url || '/', `http://127.0.0.1:${VITE_PORT}`);
        let pathname = decodeURIComponent(parsedUrl.pathname || '/');
        if (pathname.includes('\0')) {
            res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
            res.end('Bad Request');
            return;
        }
        // Authenticated loopback HTTP 206 Range media fallback endpoint for <video>/<audio> when local-media:// fails
        if (pathname === '/__flowcue_media__') {
            const corsOrigin = getAllowedCorsOrigin(req);
            const baseHeaders = {
                'Accept-Ranges': 'bytes',
                'Cache-Control': 'no-store',
                'Vary': 'Origin',
            };
            if (corsOrigin) {
                baseHeaders['Access-Control-Allow-Origin'] = corsOrigin;
                baseHeaders['Access-Control-Allow-Methods'] = 'GET, HEAD, OPTIONS';
                baseHeaders['Access-Control-Allow-Headers'] = 'Range, Content-Type, X-FlowCue-Ctrl-Token';
            }
            if (req.method === 'OPTIONS') {
                res.writeHead(204, baseHeaders);
                res.end();
                return;
            }
            const qToken = String(parsedUrl.searchParams.get('token') || '');
            let tokenOk = isValidCtrlToken(req);
            if (!tokenOk && qToken && CTRL_TOKEN) {
                const a = Buffer.from(qToken, 'utf8');
                const b = Buffer.from(CTRL_TOKEN, 'utf8');
                tokenOk = a.length === b.length && crypto.timingSafeEqual(a, b);
            }
            if (!tokenOk) {
                res.writeHead(403, { ...baseHeaders, 'Content-Type': 'text/plain; charset=utf-8' });
                res.end('Forbidden');
                return;
            }
            const rawMediaPath = String(parsedUrl.searchParams.get('path') || '').trim();
            if (!rawMediaPath || rawMediaPath.includes('\0')) {
                res.writeHead(400, { ...baseHeaders, 'Content-Type': 'text/plain; charset=utf-8' });
                res.end('Missing path');
                return;
            }
            const resolvedMedia = path.resolve(rawMediaPath);
            const mExt = path.extname(resolvedMedia).toLowerCase();
            if (!ALLOWED_VR_FILE_EXTS.has(mExt)) {
                res.writeHead(403, { ...baseHeaders, 'Content-Type': 'text/plain; charset=utf-8' });
                res.end('Forbidden extension');
                return;
            }
            if (!fs.existsSync(resolvedMedia) || !fs.statSync(resolvedMedia).isFile()) {
                res.writeHead(404, { ...baseHeaders, 'Content-Type': 'text/plain; charset=utf-8' });
                res.end('Not Found');
                return;
            }
            const EXTRA_MIME = {
                '.mov': 'video/quicktime', '.mkv': 'video/x-matroska', '.avi': 'video/x-msvideo',
                '.m4v': 'video/mp4', '.flv': 'video/x-flv', '.wmv': 'video/x-ms-wmv', '.ts': 'video/mp2t',
                '.m4a': 'audio/mp4', '.aac': 'audio/aac', '.ogg': 'audio/ogg', '.flac': 'audio/flac',
                '.bmp': 'image/bmp', '.tif': 'image/tiff', '.tiff': 'image/tiff',
                '.srt': 'application/x-subrip', '.vtt': 'text/vtt', '.lrc': 'text/plain; charset=utf-8',
                '.txt': 'text/plain; charset=utf-8',
            };
            const mStat = fs.statSync(resolvedMedia);
            const mSize = mStat.size;
            const mMime = MIME_MAP[mExt] || EXTRA_MIME[mExt] || 'application/octet-stream';
            const mRange = req.headers.range;
            let start = 0;
            let end = Math.max(0, mSize - 1);
            let status = 200;
            if (mRange) {
                const match = /^bytes=(\d*)-(\d*)$/i.exec(String(mRange).trim());
                if (!match) {
                    res.writeHead(416, { ...baseHeaders, 'Content-Range': `bytes */${mSize}` });
                    res.end();
                    return;
                }
                if (match[1] === '' && match[2] !== '') {
                    const suffixLen = Math.min(mSize, parseInt(match[2], 10));
                    start = Math.max(0, mSize - suffixLen);
                } else {
                    start = parseInt(match[1] || '0', 10);
                    if (match[2] !== '') end = Math.min(end, parseInt(match[2], 10));
                }
                if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start > end || start >= mSize) {
                    res.writeHead(416, { ...baseHeaders, 'Content-Range': `bytes */${mSize}` });
                    res.end();
                    return;
                }
                status = 206;
            }
            const chunkLen = Math.max(0, end - start + 1);
            const outHeaders = {
                ...baseHeaders,
                'Content-Type': mMime,
                'Content-Length': String(chunkLen),
            };
            if (status === 206) {
                outHeaders['Content-Range'] = `bytes ${start}-${end}/${mSize}`;
            }
            res.writeHead(status, outHeaders);
            if (req.method === 'HEAD') {
                res.end();
                return;
            }
            const stream = fs.createReadStream(resolvedMedia, { start, end });
            res.on('close', () => { try { stream.destroy(); } catch (_) {} });
            stream.on('error', () => { try { if (!res.writableEnded) res.end(); } catch (_) {} });
            stream.pipe(res);
            return;
        }
        if (pathname === '/' || pathname === '') {
            pathname = '/index.html';
        }
        const relPath = pathname.replace(/^[/\\]+/, '');
        const relParts = relPath.split(/[/\\]+/).filter(Boolean);
        if (!relPath || relParts.some(seg => seg === '..' || seg.startsWith('.'))) {
            res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8' });
            res.end('Forbidden');
            return;
        }
        let filePath = path.resolve(VIDEOKIT_SRC, relPath);
        if (!isPathInsideRoot(filePath, VIDEOKIT_SRC)) {
            res.writeHead(403, { 'Content-Type': 'text/plain; charset=utf-8' });
            res.end('Forbidden');
            return;
        }
        if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
            const altPath = path.resolve(VIDEOKIT_ROOT, relPath);
            if (isPathInsideRoot(altPath, VIDEOKIT_ROOT) && fs.existsSync(altPath) && fs.statSync(altPath).isFile()) {
                filePath = altPath;
            } else {
                res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
                res.end('Not Found');
                return;
            }
        }

        const ext = path.extname(filePath).toLowerCase();
        const contentType = MIME_MAP[ext] || 'application/octet-stream';
        const stat = fs.statSync(filePath);
        const range = req.headers.range;
        const corsOrigin = getAllowedCorsOrigin(req);
        const corsHeaders = corsOrigin
            ? { 'Access-Control-Allow-Origin': corsOrigin, 'Vary': 'Origin' }
            : { 'Vary': 'Origin' };

        if (range) {
            const parts = range.replace(/bytes=/, '').split('-');
            const start = Math.max(0, Math.min(stat.size - 1, parseInt(parts[0], 10) || 0));
            const rawEnd = parts[1] ? parseInt(parts[1], 10) : stat.size - 1;
            const end = Math.max(start, Math.min(stat.size - 1, Number.isFinite(rawEnd) ? rawEnd : stat.size - 1));
            const chunkSize = Math.max(0, end - start + 1);
            res.writeHead(206, {
                'Content-Range': `bytes ${start}-${end}/${stat.size}`,
                'Accept-Ranges': 'bytes',
                'Content-Length': chunkSize,
                'Content-Type': contentType,
                ...corsHeaders,
            });
            fs.createReadStream(filePath, { start, end }).pipe(res);
        } else {
            res.writeHead(200, {
                'Content-Length': stat.size,
                'Content-Type': contentType,
                'Cache-Control': 'no-cache',
                ...corsHeaders,
            });
            fs.createReadStream(filePath).pipe(res);
        }
    } catch (err) {
        res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
        res.end('Internal Server Error');
    }
});

staticServer.on('error', (err) => {
    console.warn('[FlowCue-Reels] Static server port warning:', err.message);
});

staticServer.listen(VITE_PORT, '127.0.0.1', () => {
    console.log(`[FlowCue-Reels] Static server listening on http://127.0.0.1:${VITE_PORT}`);
});

function getWindowHwndNumber(win) {
    if (!win || win.isDestroyed()) return 0;
    try {
        const buf = win.getNativeWindowHandle();
        if (!buf || !buf.length) return 0;
        if (buf.length >= 8) {
            return Number(buf.readBigUInt64LE(0));
        }
        return buf.readUInt32LE(0);
    } catch (e) {
        return 0;
    }
}

async function activateBatchReelsInRenderer(win) {
    if (!win || win.isDestroyed()) return;
    // 首次激活直接复用启动时已合并好的预设；之后（页面重载/手动重新激活）再重新合并磁盘最新快照
    const mergedPresets = _startupMergedPresets || syncAndBackupPresetFiles();
    _startupMergedPresets = null;
    const presetsJson = JSON.stringify(mergedPresets);
    const enhancementsCode = getEnhancementsCode();
    const script = `
    (function() {
        try {
            window.__FLOWCUE_VITE_PORT__ = ${VITE_PORT};
            window.__FLOWCUE_CTRL_PORT__ = ${CTRL_PORT};
            window.__FLOWCUE_CTRL_TOKEN__ = ${JSON.stringify(CTRL_TOKEN)};
            // 恢复/合并所有持久化的字幕预设、覆层预设、字幕对齐语言及批量任务队列到 localStorage
            const diskPresets = ${presetsJson};
            const latestValueKeys = new Set([
                'reels_align_language',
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
            ]);
            const safeSetPresetJson = (key, objOrStr) => {
                const raw = typeof objOrStr === 'string' ? objOrStr : JSON.stringify(objOrStr);
                try {
                    localStorage.setItem(key, raw);
                } catch (_) {
                    try {
                        const parsed = typeof objOrStr === 'string' ? JSON.parse(objOrStr) : objOrStr;
                        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                            const slim = {};
                            for (const [pk, pv] of Object.entries(parsed)) {
                                if (pv && typeof pv === 'object' && !Array.isArray(pv)) {
                                    const copy = { ...pv };
                                    delete copy.thumbnail;
                                    slim[pk] = copy;
                                } else {
                                    slim[pk] = pv;
                                }
                            }
                            localStorage.setItem(key, JSON.stringify(slim));
                        }
                    } catch (_) {}
                }
            };
            const pickNewerItem = (a, b) => {
                if (a === undefined) return b;
                if (b === undefined) return a;
                if (a && b && typeof a === 'object' && typeof b === 'object' && !Array.isArray(a) && !Array.isArray(b)) {
                    const aMod = !!(a.meta && a.meta.userModified);
                    const bMod = !!(b.meta && b.meta.userModified);
                    const tA = a.updatedAt ? Date.parse(a.updatedAt) : 0;
                    const tB = b.updatedAt ? Date.parse(b.updatedAt) : 0;
                    if (Number.isFinite(tA) && Number.isFinite(tB) && tA > 0 && tB > 0 && tA !== tB) {
                        return tB >= tA ? b : a;
                    }
                    if (aMod && !bMod) return a;
                    if (bMod && !aMod) return b;
                } else if (a && typeof a === 'object' && !Array.isArray(a) && Array.isArray(b)) {
                    if (a.updatedAt || a.meta) return a;
                }
                return b;
            };
            if (diskPresets && typeof diskPresets === 'object') {
                for (const [k, diskValStr] of Object.entries(diskPresets)) {
                    if (typeof diskValStr !== 'string' || !diskValStr) continue;
                    if (latestValueKeys.has(k)) {
                        safeSetPresetJson(k, diskValStr);
                        continue;
                    }
                    const curStr = localStorage.getItem(k);
                    if (!curStr || curStr === '{}' || curStr === '[]') {
                        safeSetPresetJson(k, diskValStr);
                    } else {
                        try {
                            const diskObj = JSON.parse(diskValStr);
                            const curObj = JSON.parse(curStr);
                            if (diskObj && curObj && typeof diskObj === 'object' && typeof curObj === 'object' && !Array.isArray(diskObj)) {
                                if (k === 'reels_subtitle_presets') {
                                    const mergedDefault = {
                                        ...((diskObj.default && typeof diskObj.default === 'object' && !Array.isArray(diskObj.default)) ? diskObj.default : {}),
                                        ...((curObj.default && typeof curObj.default === 'object' && !Array.isArray(curObj.default)) ? curObj.default : {}),
                                    };
                                    const mergedPresets = {
                                        ...((diskObj.presets && typeof diskObj.presets === 'object' && !Array.isArray(diskObj.presets)) ? diskObj.presets : {}),
                                    };
                                    const curPresets = (curObj.presets && typeof curObj.presets === 'object' && !Array.isArray(curObj.presets)) ? curObj.presets : {};
                                    for (const [pk, pv] of Object.entries(curPresets)) {
                                        mergedPresets[pk] = pickNewerItem(mergedPresets[pk], pv);
                                    }
                                    const mergedGroups = {
                                        ...((diskObj.presetGroups && typeof diskObj.presetGroups === 'object' && !Array.isArray(diskObj.presetGroups)) ? diskObj.presetGroups : {}),
                                        ...((curObj.presetGroups && typeof curObj.presetGroups === 'object' && !Array.isArray(curObj.presetGroups)) ? curObj.presetGroups : {}),
                                    };
                                    safeSetPresetJson(k, {
                                        default: mergedDefault,
                                        presets: mergedPresets,
                                        presetGroups: mergedGroups,
                                    });
                                } else {
                                    const mergedObj = { ...diskObj };
                                    for (const [pk, pv] of Object.entries(curObj)) {
                                        mergedObj[pk] = pickNewerItem(mergedObj[pk], pv);
                                    }
                                    safeSetPresetJson(k, mergedObj);
                                }
                            }
                        } catch (_) {}
                    }
                }
            }

            // 立即应用已保存的字幕核对对齐语言（防止页面初始化早于磁盘快照恢复而退回英语）
            const savedAlignLang = localStorage.getItem('reels_align_language');
            if (savedAlignLang) {
                try {
                    const rbtLangEl = document.getElementById('rbt-align-lang');
                    if (rbtLangEl) rbtLangEl.value = savedAlignLang;
                    const mainLangEl = document.getElementById('reels-align-lang');
                    if (mainLangEl) mainLangEl.value = savedAlignLang;
                    if (typeof window._rbtSetAlignLanguage === 'function') {
                        window._rbtSetAlignLanguage(savedAlignLang);
                    }
                } catch (_) {}
            }

            // 若磁盘备份中有 reels_batch_config_autosave 且当前内存任务为空，立即触发恢复
            try {
                if ((!window._reelsState?.tasks || window._reelsState.tasks.length === 0) &&
                    localStorage.getItem('reels_batch_config_autosave') &&
                    typeof _batchAutoRestore === 'function') {
                    _batchAutoRestore();
                }
            } catch (_) {}

            if (!document.getElementById('flowcue-embedded-style')) {
                const style = document.createElement('style');
                style.id = 'flowcue-embedded-style';
                style.textContent = \`
                    body.flowcue-embedded header.titlebar {
                        display: none !important;
                    }
                    body.flowcue-embedded #path-warning-banner {
                        display: none !important;
                    }
                    body.flowcue-embedded .app {
                        height: 100vh !important;
                        display: flex !important;
                        flex-direction: column !important;
                    }
                    body.flowcue-embedded main.content {
                        flex: 1 !important;
                        height: 100vh !important;
                        max-height: 100vh !important;
                        padding: 6px 10px !important;
                        overflow: auto !important;
                    }
                \`;
                document.head.appendChild(style);
            }
            document.body.classList.add('flowcue-embedded');
            localStorage.setItem('pathWarningDismissed', '1');
            const reelsTabBtn = document.querySelector('button.tab[data-tab="batch-reels"]');
            if (reelsTabBtn) {
                reelsTabBtn.click();
            }
            if (typeof _loadSavedPresets === 'function') {
                try { _loadSavedPresets(); } catch (_) {}
            }
            setTimeout(() => {
                if (typeof reelsPreviewZoom === 'function') {
                    reelsPreviewZoom('fit');
                }
            }, 250);
            return true;
        } catch (err) {
            console.error('[FlowCue-Reels] activate error:', err);
            return false;
        }
    })();
    `;
    try {
        await win.webContents.executeJavaScript(script, true);
        if (enhancementsCode) {
            await win.webContents.executeJavaScript(enhancementsCode, true);
        }
    } catch (e) {
        console.warn('[FlowCue-Reels] activateBatchReelsInRenderer failed:', e.message);
    }
}

async function activateVisualReviewInRenderer(win) {
    if (!win || win.isDestroyed()) return;
    const enhancementsCode = getEnhancementsCode();

    const script = `
    (function() {
        try {
            window.__FLOWCUE_VITE_PORT__ = ${VITE_PORT};
            window.__FLOWCUE_CTRL_PORT__ = ${CTRL_PORT};
            window.__FLOWCUE_CTRL_TOKEN__ = ${JSON.stringify(CTRL_TOKEN)};
            if (!document.getElementById('flowcue-embedded-style')) {
                const style = document.createElement('style');
                style.id = 'flowcue-embedded-style';
                style.textContent = \`
                    body.flowcue-embedded header.titlebar {
                        display: none !important;
                    }
                    body.flowcue-embedded #path-warning-banner {
                        display: none !important;
                    }
                    body.flowcue-embedded aside.media-sidebar {
                        display: none !important;
                    }
                    body.flowcue-embedded .app {
                        height: 100vh !important;
                        display: flex !important;
                        flex-direction: column !important;
                    }
                    body.flowcue-embedded main.content {
                        flex: 1 !important;
                        height: 100vh !important;
                        max-height: 100vh !important;
                        padding: 6px 10px !important;
                        overflow: auto !important;
                    }
                \`;
                document.head.appendChild(style);
            }
            document.body.classList.add('flowcue-embedded');
            localStorage.setItem('pathWarningDismissed', '1');
            const mediaTabBtn = document.querySelector('button.tab[data-tab="media"]');
            if (mediaTabBtn) {
                mediaTabBtn.click();
            }
            const vrSubBtn = document.querySelector('button.sidebar-item[data-subtab="media-visualreview"]');
            if (vrSubBtn) {
                vrSubBtn.click();
            }
            return true;
        } catch (err) {
            console.error('[FlowCue-VisualReview] activate error:', err);
            return false;
        }
    })();
    `;
    try {
        await win.webContents.executeJavaScript(script, true);
        if (enhancementsCode) {
            await win.webContents.executeJavaScript(enhancementsCode, true);
        }
    } catch (e) {
        console.warn('[FlowCue-VisualReview] activateVisualReviewInRenderer failed:', e.message);
    }
}

async function injectVisualReviewFolderIntoRenderer(win, folderPath) {
    if (!win || win.isDestroyed() || !folderPath) return { ok: false, error: '窗口或文件夹路径无效' };
    const serializedPath = JSON.stringify(String(folderPath));
    const js = `
    (async function() {
        const folderPath = ${serializedPath};
        const mediaTabBtn = document.querySelector('button.tab[data-tab="media"]');
        if (mediaTabBtn && !mediaTabBtn.classList.contains('active')) {
            mediaTabBtn.click();
        }
        const vrSubBtn = document.querySelector('button.sidebar-item[data-subtab="media-visualreview"]');
        if (vrSubBtn && !vrSubBtn.classList.contains('active')) {
            vrSubBtn.click();
        }
        if (typeof window.visualReviewLoadDroppedFolder === 'function') {
            await window.visualReviewLoadDroppedFolder(folderPath, { silent: false });
            return { ok: true, folderPath };
        }
        throw new Error('visualReviewLoadDroppedFolder 尚未就绪');
    })();
    `;
    return await win.webContents.executeJavaScript(js, true);
}

function enrichPayloadFromManifest(payload) {
    const data = { ...(payload || {}) };
    const manifestPath = data.manifest_path || data.project_path || '';
    if (manifestPath && fs.existsSync(manifestPath)) {
        try {
            const m = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
            if (!data.duration && (m.total_duration || m.output_duration)) {
                data.duration = Number(m.total_duration || m.output_duration || 0);
            }
            if ((!Array.isArray(data.words) || data.words.length === 0) && Array.isArray(m.merged_words)) {
                data.words = m.merged_words;
            }
            if ((!Array.isArray(data.segments) || data.segments.length === 0) && Array.isArray(m.clips)) {
                data.segments = m.clips;
            }
        } catch (_) {}
    }
    if (!data.srt_content && data.srt_path && fs.existsSync(data.srt_path)) {
        try {
            data.srt_content = fs.readFileSync(data.srt_path, 'utf8');
        } catch (_) {}
    }
    return data;
}

async function injectFlowCueTaskIntoRenderer(win, rawPayload) {
    if (!win || win.isDestroyed()) {
        throw new Error('Reels 窗口尚未就绪');
    }
    const payload = enrichPayloadFromManifest(rawPayload);
    const serialized = JSON.stringify(payload || {});
    const js = `
    (async function() {
        const data = ${serialized};
        const normPath = (p) => String(p || '').replace(/\\\\/g, '/').trim().toLowerCase();
        const targetVideoNorm = normPath(data.video_path || data.output_path || '');

        const reelsTabBtn = document.querySelector('button.tab[data-tab="batch-reels"]');
        if (reelsTabBtn && !reelsTabBtn.classList.contains('active')) {
            reelsTabBtn.click();
        }
        if (typeof window.reelsCreateTaskFromAutoEditResult !== 'function') {
            throw new Error('reelsCreateTaskFromAutoEditResult 尚未加载完成');
        }

        // 检查当前队列中是否已存在相同视频路径的任务
        const existingTasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
        const existingIdx = targetVideoNorm
            ? existingTasks.findIndex(t => normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || '') === targetVideoNorm)
            : -1;

        if (data.skip_if_exists && existingIdx >= 0) {
            return {
                ok: true,
                skippedExisting: true,
                taskId: existingTasks[existingIdx]?.id || '',
                fileName: existingTasks[existingIdx]?.fileName || '',
                segmentCount: Array.isArray(existingTasks[existingIdx]?.segments) ? existingTasks[existingIdx].segments.length : 0,
                totalTasks: existingTasks.length,
            };
        }

        // 用户主动导入或重新拼接送入时，从已手动清除名单中移除该路径，并移除旧重复项以避免重复堆叠
        if (!data.skip_if_exists && targetVideoNorm) {
            try {
                const dismissed = JSON.parse(localStorage.getItem('flowcue_dismissed_archive_paths') || '[]');
                if (Array.isArray(dismissed) && dismissed.includes(targetVideoNorm)) {
                    const nextDismissed = dismissed.filter(p => p !== targetVideoNorm);
                    localStorage.setItem('flowcue_dismissed_archive_paths', JSON.stringify(nextDismissed));
                }
            } catch (_) {}

            if (existingIdx >= 0) {
                const oldTaskId = existingTasks[existingIdx]?.id;
                existingTasks.splice(existingIdx, 1);
                try {
                    if (typeof _batchTableState === 'object' && Array.isArray(_batchTableState?.tabs)) {
                        for (const tab of _batchTableState.tabs) {
                            if (Array.isArray(tab?.tasks)) {
                                tab.tasks = tab.tasks.filter(t => t?.id !== oldTaskId && normPath(t?.videoPath || t?.bgPath || '') !== targetVideoNorm);
                            }
                        }
                    }
                } catch (_) {}
            }
        }

        const autoEditResult = {
            output_path: data.video_path || data.output_path || '',
            srt_path: data.srt_path || '',
            output_duration: Number(data.duration || data.output_duration || 0),
            project_path: data.manifest_path || data.project_path || '',
            output_dir: data.output_dir || '',
            review_segments: Array.isArray(data.segments) ? data.segments : [],
        };
        const task = await window.reelsCreateTaskFromAutoEditResult(autoEditResult, {
            baseName: data.project_name || undefined,
            skipRecoveryCollection: true,
        });

        // 优先使用 FlowCue Gladia 核对对齐后的全片绝对时间轴逐词数组 (data.words / merged_words)
        // 精确绑定到每个 SRT 句段，确保视频原速或加速导出时，逐词卡拉OK动画与人声 100% 严丝合缝！
        if (task && Array.isArray(task.segments) && task.segments.length > 0) {
            const globalWords = Array.isArray(data.words) ? data.words : [];
            if (globalWords.length > 0) {
                for (const seg of task.segments) {
                    const sStart = Number(seg.start || 0);
                    const sEnd = Number(seg.end || 0);
                    const matched = globalWords.filter(w => {
                        const ws = Number(w.start ?? 0);
                        const we = Number(w.end ?? ws);
                        const mid = (ws + we) * 0.5;
                        return mid >= (sStart - 0.12) && mid <= (sEnd + 0.12);
                    }).map(w => ({
                        word: String(w.word || '').trim(),
                        start: Number(w.start || 0),
                        end: Number(w.end || 0),
                    })).filter(w => w.word);
                    if (matched.length > 0) {
                        seg.words = matched;
                    }
                }
            }
            // 同步更新批量表格归档快照
            if (typeof window.reelsArchiveTaskToActiveBatchTab === 'function') {
                try { window.reelsArchiveTaskToActiveBatchTab(task); } catch (_) {}
            }
        }

        // 若 FlowCue 传入了自动生成的透明 PNG 标题卡片 / 电话卡片覆层，自动按时间轴挂载到该任务
        let injectedCardCount = 0;
        if (task && Array.isArray(data.reels_card_overlays) && data.reels_card_overlays.length > 0) {
            try {
                if (typeof window.flowcueInjectReelsCardOverlays === 'function') {
                    injectedCardCount = window.flowcueInjectReelsCardOverlays(task, data.reels_card_overlays);
                }
            } catch (_) {}
        }

        // 立即持久化当前任务队列到 localStorage 及磁盘双备份，确保关闭软件重启后任务绝不丢失
        if (typeof _batchAutoSave === 'function') {
            try { _batchAutoSave({ skipSync: true }); } catch (_) {}
        }
        if (typeof window.__flowcueBackupStorageNow === 'function') {
            try { window.__flowcueBackupStorageNow(); } catch (_) {}
        }

        if (typeof _renderBatchTable === 'function') {
            try { _renderBatchTable(); } catch (_) {}
        }
        if (typeof _renderTaskList === 'function') {
            try { _renderTaskList(); } catch (_) {}
        } else if (typeof window._renderTaskList === 'function') {
            try { window._renderTaskList(); } catch (_) {}
        }
        if (typeof reelsPreviewZoom === 'function') {
            setTimeout(() => reelsPreviewZoom('fit'), 150);
        }
        if (typeof reelsUpdatePreview === 'function') {
            reelsUpdatePreview(true);
        }
        if (!data._silentToast && typeof showToast === 'function') {
            showToast('🎬 已从 FlowCue 导入成片与精确字幕时间轴: ' + (task?.fileName || ''), 'success', 4500);
        }
        return {
            ok: true,
            taskId: task?.id || '',
            fileName: task?.fileName || '',
            segmentCount: Array.isArray(task?.segments) ? task.segments.length : 0,
            cardCount: injectedCardCount,
            totalTasks: window._reelsState?.tasks?.length || 0,
        };
    })();
    `;
    return await win.webContents.executeJavaScript(js, true);
}

async function injectTaskBatchIntoRenderer(win, rawItems, options = {}) {
    if (!win || win.isDestroyed()) {
        throw new Error('Reels 窗口尚未就绪');
    }
    const items = Array.isArray(rawItems) ? rawItems : [];
    if (items.length === 0) {
        return { ok: true, count: 0, totalTasks: 0, results: [] };
    }
    const CHUNK_SIZE = 25;
    const silentAll = !!options.silentToast;
    const allResults = [];

    for (let offset = 0; offset < items.length; offset += CHUNK_SIZE) {
        const chunkRaw = items.slice(offset, offset + CHUNK_SIZE);
        const chunk = chunkRaw.map(enrichPayloadFromManifest);
        const isFinalChunk = (offset + CHUNK_SIZE) >= items.length;
        const serializedChunk = JSON.stringify(chunk);
        const js = `
        (async function() {
            const batch = ${serializedChunk};
            const isFinalChunk = ${isFinalChunk ? 'true' : 'false'};
            const totalBatchCount = ${items.length};
            const silentAll = ${silentAll ? 'true' : 'false'};
            const normPath = (p) => String(p || '').replace(/\\\\/g, '/').trim().toLowerCase();

            const reelsTabBtn = document.querySelector('button.tab[data-tab="batch-reels"]');
            if (reelsTabBtn && !reelsTabBtn.classList.contains('active')) {
                reelsTabBtn.click();
            }
            if (typeof window.reelsCreateTaskFromAutoEditResult !== 'function') {
                throw new Error('reelsCreateTaskFromAutoEditResult 尚未加载完成');
            }

            // 暂缓批量循环内每条任务都会触发的表格重绘、磁盘备份与媒体解码器重建（避免 38× 重绘 + 152× local-media 抢占超时）
            const noop = () => {};
            const saved = [];
            const deferGlobal = (name, replacement = noop) => {
                let winOrig = undefined;
                let winSet = false;
                try {
                    winOrig = window[name];
                } catch (_) {}
                let bareOrig = undefined;
                let bareSet = false;
                try {
                    if (name === '_renderBatchTable' && typeof _renderBatchTable === 'function') bareOrig = _renderBatchTable;
                    else if (name === '_renderTaskList' && typeof _renderTaskList === 'function') bareOrig = _renderTaskList;
                    else if (name === 'reelsSelectTask' && typeof reelsSelectTask === 'function') bareOrig = reelsSelectTask;
                    else if (name === 'reelsUpdatePreview' && typeof reelsUpdatePreview === 'function') bareOrig = reelsUpdatePreview;
                    else if (name === 'reelsOnWorkModeChange' && typeof reelsOnWorkModeChange === 'function') bareOrig = reelsOnWorkModeChange;
                    else if (name === '_batchAutoSave' && typeof _batchAutoSave === 'function') bareOrig = _batchAutoSave;
                    else if (name === '__flowcueBackupStorageNow' && typeof __flowcueBackupStorageNow === 'function') bareOrig = __flowcueBackupStorageNow;
                } catch (_) {}
                const sameBinding = (typeof winOrig === 'function' && bareOrig === winOrig);
                if (typeof winOrig === 'function' && winOrig !== replacement) {
                    try {
                        window[name] = replacement;
                        winSet = true;
                    } catch (_) {}
                }
                if (!sameBinding && typeof bareOrig === 'function' && bareOrig !== replacement) {
                    try {
                        if (name === '_renderBatchTable') { _renderBatchTable = replacement; bareSet = true; }
                        else if (name === '_renderTaskList') { _renderTaskList = replacement; bareSet = true; }
                        else if (name === 'reelsSelectTask') { reelsSelectTask = replacement; bareSet = true; }
                        else if (name === 'reelsUpdatePreview') { reelsUpdatePreview = replacement; bareSet = true; }
                        else if (name === 'reelsOnWorkModeChange') { reelsOnWorkModeChange = replacement; bareSet = true; }
                        else if (name === '_batchAutoSave') { _batchAutoSave = replacement; bareSet = true; }
                        else if (name === '__flowcueBackupStorageNow') { __flowcueBackupStorageNow = replacement; bareSet = true; }
                    } catch (_) {}
                }
                saved.push({ name, winOrig, winSet, bareOrig, bareSet });
            };
            const restoreAllDeferred = () => {
                for (let i = saved.length - 1; i >= 0; i--) {
                    const s = saved[i];
                    if (s.winSet && typeof s.winOrig === 'function') {
                        try {
                            window[s.name] = s.winOrig;
                        } catch (_) {}
                    }
                    if (s.bareSet && typeof s.bareOrig === 'function') {
                        try {
                            if (s.name === '_renderBatchTable') _renderBatchTable = s.bareOrig;
                            else if (s.name === '_renderTaskList') _renderTaskList = s.bareOrig;
                            else if (s.name === 'reelsSelectTask') reelsSelectTask = s.bareOrig;
                            else if (s.name === 'reelsUpdatePreview') reelsUpdatePreview = s.bareOrig;
                            else if (s.name === 'reelsOnWorkModeChange') reelsOnWorkModeChange = s.bareOrig;
                            else if (s.name === '_batchAutoSave') _batchAutoSave = s.bareOrig;
                            else if (s.name === '__flowcueBackupStorageNow') __flowcueBackupStorageNow = s.bareOrig;
                        } catch (_) {}
                    }
                }
            };

            deferGlobal('_renderBatchTable');
            deferGlobal('_renderTaskList');
            deferGlobal('reelsSelectTask');
            deferGlobal('reelsUpdatePreview');
            deferGlobal('reelsOnWorkModeChange');
            deferGlobal('_batchAutoSave');
            deferGlobal('__flowcueBackupStorageNow');

            const chunkResults = [];
            let lastTaskId = '';
            try {
                for (const data of batch) {
                    const targetVideoNorm = normPath(data.video_path || data.output_path || '');
                    const existingTasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
                    const existingIdx = targetVideoNorm
                        ? existingTasks.findIndex(t => normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || '') === targetVideoNorm)
                        : -1;

                    if (data.skip_if_exists && existingIdx >= 0) {
                        chunkResults.push({
                            ok: true,
                            skippedExisting: true,
                            taskId: existingTasks[existingIdx]?.id || '',
                            fileName: existingTasks[existingIdx]?.fileName || '',
                            segmentCount: Array.isArray(existingTasks[existingIdx]?.segments) ? existingTasks[existingIdx].segments.length : 0,
                            totalTasks: existingTasks.length,
                        });
                        continue;
                    }

                    if (!data.skip_if_exists && targetVideoNorm) {
                        try {
                            const dismissed = JSON.parse(localStorage.getItem('flowcue_dismissed_archive_paths') || '[]');
                            if (Array.isArray(dismissed) && dismissed.includes(targetVideoNorm)) {
                                localStorage.setItem('flowcue_dismissed_archive_paths', JSON.stringify(dismissed.filter(p => p !== targetVideoNorm)));
                            }
                        } catch (_) {}
                        if (existingIdx >= 0) {
                            const oldTaskId = existingTasks[existingIdx]?.id;
                            existingTasks.splice(existingIdx, 1);
                            try {
                                if (typeof _batchTableState === 'object' && Array.isArray(_batchTableState?.tabs)) {
                                    for (const tab of _batchTableState.tabs) {
                                        if (Array.isArray(tab?.tasks)) {
                                            tab.tasks = tab.tasks.filter(t => t?.id !== oldTaskId && normPath(t?.videoPath || t?.bgPath || '') !== targetVideoNorm);
                                        }
                                    }
                                }
                            } catch (_) {}
                        }
                    }

                    const autoEditResult = {
                        output_path: data.video_path || data.output_path || '',
                        srt_path: data.srt_path || '',
                        srt_content: data.srt_content || '',
                        output_duration: Number(data.duration || data.output_duration || 0),
                        project_path: data.manifest_path || data.project_path || '',
                        output_dir: data.output_dir || '',
                        review_segments: Array.isArray(data.segments) ? data.segments : [],
                    };
                    const task = await window.reelsCreateTaskFromAutoEditResult(autoEditResult, {
                        baseName: data.project_name || undefined,
                        skipRecoveryCollection: true,
                    });

                    if (task && Array.isArray(task.segments) && task.segments.length > 0) {
                        const globalWords = Array.isArray(data.words) ? data.words : [];
                        if (globalWords.length > 0) {
                            for (const seg of task.segments) {
                                const sStart = Number(seg.start || 0);
                                const sEnd = Number(seg.end || 0);
                                const matched = globalWords.filter(w => {
                                    const ws = Number(w.start ?? 0);
                                    const we = Number(w.end ?? ws);
                                    const mid = (ws + we) * 0.5;
                                    return mid >= (sStart - 0.12) && mid <= (sEnd + 0.12);
                                }).map(w => ({
                                    word: String(w.word || '').trim(),
                                    start: Number(w.start || 0),
                                    end: Number(w.end || 0),
                                })).filter(w => w.word);
                                if (matched.length > 0) seg.words = matched;
                            }
                        }
                        if (typeof window.reelsArchiveTaskToActiveBatchTab === 'function') {
                            try { window.reelsArchiveTaskToActiveBatchTab(task); } catch (_) {}
                        }
                    }

                    let injectedCardCount = 0;
                    if (task && Array.isArray(data.reels_card_overlays) && data.reels_card_overlays.length > 0) {
                        try {
                            if (typeof window.flowcueInjectReelsCardOverlays === 'function') {
                                injectedCardCount = window.flowcueInjectReelsCardOverlays(task, data.reels_card_overlays);
                            }
                        } catch (_) {}
                    }

                    if (task?.id) lastTaskId = String(task.id);
                    chunkResults.push({
                        ok: true,
                        taskId: task?.id || '',
                        fileName: task?.fileName || '',
                        segmentCount: Array.isArray(task?.segments) ? task.segments.length : 0,
                        cardCount: injectedCardCount,
                        totalTasks: window._reelsState?.tasks?.length || 0,
                    });
                }
            } finally {
                restoreAllDeferred();
            }

            if (isFinalChunk) {
                try {
                    const workMode = document.getElementById('reels-work-mode');
                    if (workMode) {
                        workMode.value = 'voiced_bg';
                        if (typeof reelsOnWorkModeChange === 'function') reelsOnWorkModeChange();
                    }
                } catch (_) {}
                if (typeof _batchAutoSave === 'function') {
                    try { _batchAutoSave({ skipSync: true }); } catch (_) {}
                }
                if (typeof window.__flowcueBackupStorageNow === 'function') {
                    try { window.__flowcueBackupStorageNow(); } catch (_) {}
                }
                if (typeof _renderBatchTable === 'function') {
                    try { _renderBatchTable(); } catch (_) {}
                }
                if (typeof _renderTaskList === 'function') {
                    try { _renderTaskList(); } catch (_) {}
                } else if (typeof window._renderTaskList === 'function') {
                    try { window._renderTaskList(); } catch (_) {}
                }
                const allTasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
                if (allTasks.length > 0) {
                    let targetIdx = lastTaskId ? allTasks.findIndex(t => String(t?.id || '') === lastTaskId) : -1;
                    if (targetIdx < 0) targetIdx = Math.max(0, Math.min(allTasks.length - 1, Number(window._reelsState?.selectedIdx ?? 0)));
                    if (typeof reelsSelectTask === 'function') {
                        try { reelsSelectTask(targetIdx); } catch (_) {}
                    }
                    if (window.ReelsPreviewV2 && typeof window.ReelsPreviewV2.isOpen === 'function' && window.ReelsPreviewV2.isOpen()) {
                        try {
                            if (typeof window.ReelsPreviewV2.resetForTaskSwitch === 'function') {
                                window.ReelsPreviewV2.resetForTaskSwitch();
                            }
                        } catch (_) {}
                        setTimeout(() => {
                            try {
                                const bgEl = document.querySelector('[data-role="bg-video"]');
                                if (bgEl && (bgEl.error || bgEl.readyState < 1) && typeof window.ReelsPreviewV2?.recover === 'function') {
                                    window.ReelsPreviewV2.recover('batch-import-done');
                                }
                            } catch (_) {}
                        }, 200);
                    } else if (typeof reelsUpdatePreview === 'function') {
                        try { reelsUpdatePreview(true); } catch (_) {}
                    }
                }
                if (typeof reelsPreviewZoom === 'function') {
                    setTimeout(() => { try { reelsPreviewZoom('fit'); } catch (_) {} }, 150);
                }
                if (!silentAll && totalBatchCount > 1 && typeof showToast === 'function') {
                    showToast('🎉 已批量将 ' + totalBatchCount + ' 个合并成片送入 批量Reels！', 'success', 5000);
                }
            }
            return {
                ok: true,
                results: chunkResults,
                totalTasks: window._reelsState?.tasks?.length || 0,
            };
        })();
        `;
        const chunkRes = await win.webContents.executeJavaScript(js, true);
        if (chunkRes && Array.isArray(chunkRes.results)) {
            allResults.push(...chunkRes.results);
        }
    }

    return {
        ok: true,
        count: allResults.length,
        totalTasks: allResults.length > 0 ? allResults[allResults.length - 1].totalTasks : 0,
        results: allResults,
    };
}

function execJsWithTimeout(win, jsCode, timeoutMs = 1500) {
    if (!win || win.isDestroyed()) return Promise.resolve(null);
    return Promise.race([
        win.webContents.executeJavaScript(jsCode, true).catch(() => null),
        new Promise((resolve) => setTimeout(() => resolve(null), timeoutMs)),
    ]);
}

function isMainRendererUrl(url) {
    return !!url && url.includes(`:${VITE_PORT}`) && !url.includes('template=');
}

// 每次页面加载只执行一次完整激活（dom-ready 时），did-finish-load 时仅做轻量确认 + 排空待注入队列
function runFullActivation(win) {
    if (activationPromise && activationLoadSeq === pageLoadSeq) return activationPromise;
    activationLoadSeq = pageLoadSeq;
    const t0 = Date.now();
    const runner = WORKBENCH_MODE === 'visual-review' ? activateVisualReviewInRenderer : activateBatchReelsInRenderer;
    activationPromise = Promise.resolve()
        .then(() => runner(win))
        .catch((e) => console.warn('[FlowCue-Reels] activation failed:', e && e.message))
        .then(() => console.log(`[FlowCue-Reels] 工作台激活完成 (${WORKBENCH_MODE}, 耗时 ${Date.now() - t0}ms, 启动后 ${bootElapsed()})`));
    return activationPromise;
}

async function ensureWorkbenchAfterLoad(win) {
    if (!win || win.isDestroyed()) return;
    const js = WORKBENCH_MODE === 'visual-review'
        ? `(function() {
            try {
                document.body.classList.add('flowcue-embedded');
                const mediaTabBtn = document.querySelector('button.tab[data-tab="media"]');
                if (mediaTabBtn && !mediaTabBtn.classList.contains('active')) mediaTabBtn.click();
                const vrSubBtn = document.querySelector('button.sidebar-item[data-subtab="media-visualreview"]');
                if (vrSubBtn && !vrSubBtn.classList.contains('active')) vrSubBtn.click();
                return true;
            } catch (_) { return false; }
        })();`
        : `(function() {
            try {
                document.body.classList.add('flowcue-embedded');
                const reelsTabBtn = document.querySelector('button.tab[data-tab="batch-reels"]');
                if (reelsTabBtn && !reelsTabBtn.classList.contains('active')) reelsTabBtn.click();
                if (typeof _loadSavedPresets === 'function') {
                    try { _loadSavedPresets(); } catch (_) {}
                }
                setTimeout(() => {
                    if (typeof reelsPreviewZoom === 'function') reelsPreviewZoom('fit');
                }, 250);
                return true;
            } catch (_) { return false; }
        })();`;
    try {
        await win.webContents.executeJavaScript(js, true);
    } catch (e) {
        console.warn('[FlowCue-Reels] ensureWorkbenchAfterLoad failed:', e.message);
    }
}

let _drainingPending = false;
async function drainPendingTasks(win) {
    if (_drainingPending) return;
    _drainingPending = true;
    try {
        while (pendingTasks.length > 0 && pageActivated && win && !win.isDestroyed()) {
            const nextPayload = pendingTasks.shift();
            try {
                if (nextPayload && nextPayload._batchItems) {
                    await injectTaskBatchIntoRenderer(win, nextPayload._batchItems);
                } else if (WORKBENCH_MODE === 'visual-review' && nextPayload?.folder_path) {
                    await injectVisualReviewFolderIntoRenderer(win, nextPayload.folder_path);
                } else {
                    await injectFlowCueTaskIntoRenderer(win, nextPayload);
                }
            } catch (e) {
                console.error('[FlowCue-Reels] Pending task inject failed:', e);
            }
        }
    } finally {
        _drainingPending = false;
    }
}

// 2. 拦截主窗口创建，禁掉自动 DevTools 并在加载后自动进入批量Reels/素材快速审核
app.on('browser-window-created', (_event, win) => {
    const origOpenDevTools = win.webContents.openDevTools.bind(win.webContents);
    let allowManualDevTools = false;
    win.webContents.openDevTools = function (...args) {
        if (allowManualDevTools) {
            return origOpenDevTools(...args);
        }
        return undefined;
    };
    win._openDevToolsManual = () => {
        allowManualDevTools = true;
        origOpenDevTools({ mode: 'detach' });
    };

    try {
        win.setMenuBarVisibility(false);
        win.setAutoHideMenuBar(true);
        if (win.webContents && typeof win.webContents.setBackgroundThrottling === 'function') {
            win.webContents.setBackgroundThrottling(false);
        }
    } catch (_) {}

    // 如果创建的是主窗口（非隐藏的存储迁移小窗口 / 非模板窗口），立即记录句柄供 PyQt6 嵌入；
    // browser-window-created 在窗口真正 show 之前触发，此时移到屏幕外 + 隐藏任务栏按钮，嵌入前绝不外露浮动
    try {
        const bounds = win.getBounds ? win.getBounds() : { width: 0 };
        const title = String(win.getTitle ? win.getTitle() : '');
        const looksLikeMain = !capturedMainWindow && bounds.width >= 900 && !title.startsWith('模板');
        if (looksLikeMain) {
            capturedMainWindow = win;
            rendererReady = true;
            if (HIDE_UNTIL_EMBED) {
                win._flowcueHiddenUntilEmbed = true;
                try { win.setPosition(OFFSCREEN_POS, OFFSCREEN_POS); } catch (_) {}
                try { win.setSkipTaskbar(true); } catch (_) {}
                win.once('show', () => {
                    if (!win.isDestroyed() && win._flowcueHiddenUntilEmbed) {
                        try { win.setSkipTaskbar(true); } catch (_) {}
                    }
                });
            }
            console.log(`[FlowCue-Reels] 主窗口已创建 hwnd=${getWindowHwndNumber(win)} (启动后 ${bootElapsed()})`);
        }
    } catch (_) {}

    win.webContents.on('did-start-navigation', (_ev, url, isInPlace, isMainFrame) => {
        if (isMainFrame === false || isInPlace) return;
        if (isMainRendererUrl(url)) {
            capturedMainWindow = win;
            rendererReady = true;
            // 新的主框架导航（首次加载 / 重载）：重置激活状态，期间的注入请求进入待注入队列
            pageLoadSeq += 1;
            pageActivated = false;
        }
    });

    win.webContents.on('dom-ready', () => {
        const url = win.webContents.getURL() || '';
        if (isMainRendererUrl(url)) {
            capturedMainWindow = win;
            rendererReady = true;
            runFullActivation(win);
        }
    });

    win.webContents.on('did-finish-load', async () => {
        const url = win.webContents.getURL() || '';
        if (isMainRendererUrl(url)) {
            capturedMainWindow = win;
            rendererReady = true;
            const seqAtLoad = pageLoadSeq;
            await runFullActivation(win);
            await ensureWorkbenchAfterLoad(win);
            if (seqAtLoad !== pageLoadSeq) return;
            pageActivated = true;
            console.log(`[FlowCue-Reels] 页面加载完成，可接收任务 (启动后 ${bootElapsed()})`);
            await drainPendingTasks(win);
        }
    });
});

// 3. 启动控制 HTTP 服务，供 FlowCue (PyQt6) 通信
const MAX_CTRL_BODY_BYTES = 20 * 1024 * 1024;
function readJsonBody(req) {
    return new Promise((resolve, reject) => {
        let size = 0;
        const chunks = [];
        let aborted = false;
        req.on('data', (chunk) => {
            if (aborted) return;
            size += chunk.length;
            if (size > MAX_CTRL_BODY_BYTES) {
                aborted = true;
                const err = new Error('Payload too large');
                err.statusCode = 413;
                reject(err);
                return;
            }
            chunks.push(chunk);
        });
        req.on('end', () => {
            if (aborted) return;
            if (!chunks.length) return resolve({});
            try {
                resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
            } catch {
                resolve({});
            }
        });
        req.on('error', (err) => {
            if (!aborted) reject(err);
        });
    });
}

function sendJson(req, res, status, obj) {
    const payload = JSON.stringify(obj);
    const corsOrigin = getAllowedCorsOrigin(req);
    const headers = {
        'Content-Type': 'application/json; charset=utf-8',
        'Content-Length': Buffer.byteLength(payload),
        'Vary': 'Origin',
    };
    if (corsOrigin) {
        headers['Access-Control-Allow-Origin'] = corsOrigin;
        headers['Access-Control-Allow-Headers'] = 'Content-Type, X-FlowCue-Ctrl-Token';
        headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS';
    }
    res.writeHead(status, headers);
    res.end(payload);
}

const ctrlServer = http.createServer(async (req, res) => {
    const reply = (status, obj) => sendJson(req, res, status, obj);
    try {
        if (!isLoopbackHostHeader(req)) {
            return reply(403, { ok: false, error: 'Forbidden Host' });
        }
        if (req.method === 'OPTIONS') {
            if (!getAllowedCorsOrigin(req)) {
                return reply(403, { ok: false, error: 'Forbidden origin' });
            }
            return reply(200, { ok: true });
        }

        if (!isValidCtrlToken(req)) {
            return reply(403, { ok: false, error: 'Unauthorized control token' });
        }

        const parsed = new URL(req.url || '/', `http://127.0.0.1:${CTRL_PORT}`);
        const pathname = parsed.pathname;

        if (req.method === 'GET' && pathname === '/status') {
            const hwnd = getWindowHwndNumber(capturedMainWindow);
            let stateInfo = {};
            if (rendererReady && capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                try {
                    const resState = await execJsWithTimeout(
                        capturedMainWindow,
                        `({
                            taskCount: window._reelsState?.tasks?.length || 0,
                            selectedIdx: window._reelsState?.selectedIdx ?? -1,
                            isExporting: !!window._reelsState?.isExporting,
                            limitUnder3Min: !!(typeof window.flowcueGetLimitUnder3Min === 'function' ? window.flowcueGetLimitUnder3Min() : (localStorage.getItem('flowcue_reels_limit_under_3min') !== '0')),
                            slimMode: !!(typeof window.flowcueGetSlimMode === 'function' ? window.flowcueGetSlimMode() : (localStorage.getItem('flowcue_reels_slim_mode') !== '0'))
                        })`,
                        400
                    );
                    if (resState && typeof resState === 'object') {
                        stateInfo = resState;
                    }
                } catch (_) {}
            }
            return reply(200, {
                ok: true,
                ready: rendererReady && hwnd > 0,
                hwnd,
                vitePort: VITE_PORT,
                ctrlPort: CTRL_PORT,
                workbenchMode: WORKBENCH_MODE,
                presetPrimaryPath: PRESET_FILE_PRIMARY,
                presetBackupPath: PRESET_FILE_BACKUP,
                ...stateInfo,
            });
        }

        if (req.method === 'POST' && pathname === '/set-limit-under-3min') {
            const body = await readJsonBody(req);
            const checked = !!body?.checked;
            if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                await capturedMainWindow.webContents.executeJavaScript(
                    `(() => {
                        if (typeof window.flowcueSetLimitUnder3Min === 'function') {
                            return window.flowcueSetLimitUnder3Min(${checked ? 'true' : 'false'});
                        }
                        localStorage.setItem('flowcue_reels_limit_under_3min', ${checked ? "'1'" : "'0'"});
                        return ${checked ? 'true' : 'false'};
                    })()`,
                    true
                );
            }
            return reply(200, { ok: true, limitUnder3Min: checked });
        }

        if (req.method === 'POST' && pathname === '/set-slim-mode') {
            const body = await readJsonBody(req);
            const enabled = !!body?.enabled;
            if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                await capturedMainWindow.webContents.executeJavaScript(
                    `(() => {
                        if (typeof window.flowcueSetSlimMode === 'function') {
                            return window.flowcueSetSlimMode(${enabled ? 'true' : 'false'});
                        }
                        localStorage.setItem('flowcue_reels_slim_mode', ${enabled ? "'1'" : "'0'"});
                        return ${enabled ? 'true' : 'false'};
                    })()`,
                    true
                );
            }
            return reply(200, { ok: true, slimMode: enabled });
        }

        if (req.method === 'POST' && pathname === '/inject-task-cards') {
            const body = await readJsonBody(req);
            const items = Array.isArray(body?.items) ? body.items : [];
            if (!capturedMainWindow || capturedMainWindow.isDestroyed()) {
                return reply(503, { ok: false, error: '批量Reels 窗口尚未就绪' });
            }
            const serialized = JSON.stringify(items);
            const resCards = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    const items = ${serialized};
                    const normPath = (p) => String(p || '').replace(/\\\\/g, '/').trim().toLowerCase();
                    const tasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
                    let updatedTasks = 0;
                    let totalCards = 0;
                    for (const it of items) {
                        const targetNorm = normPath(it?.video_path || '');
                        if (!targetNorm || !Array.isArray(it?.reels_card_overlays) || it.reels_card_overlays.length === 0) continue;
                        const matchTask = tasks.find(t => normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || '') === targetNorm);
                        if (matchTask && typeof window.flowcueInjectReelsCardOverlays === 'function') {
                            const cnt = window.flowcueInjectReelsCardOverlays(matchTask, it.reels_card_overlays);
                            if (cnt > 0) { updatedTasks++; totalCards += cnt; }
                            const cutoff = Number(it?.trim_subtitle_before_sec || 0);
                            if (cutoff > 0.05 && typeof window.flowcueTrimLeadingSubtitlesForTask === 'function') {
                                window.flowcueTrimLeadingSubtitlesForTask(matchTask, cutoff);
                            }
                        }
                    }
                    if (updatedTasks > 0) {
                        if (typeof _batchAutoSave === 'function') { try { _batchAutoSave({ skipSync: true }); } catch (_) {} }
                        if (typeof window.__flowcueBackupStorageNow === 'function') { try { window.__flowcueBackupStorageNow(); } catch (_) {} }
                        if (typeof _renderBatchTable === 'function') { try { _renderBatchTable(); } catch (_) {} }
                    }
                    return { ok: true, updatedTasks, totalCards };
                })()`,
                true
            );
            return reply(200, resCards || { ok: true, updatedTasks: 0, totalCards: 0 });
        }

        if (req.method === 'GET' && pathname === '/get-auto-configure-context') {
            if (!rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                return reply(503, { ok: false, error: '批量Reels 窗口尚未就绪' });
            }
            const ctxData = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    if (typeof window.flowcueGetAutoConfigureContext === 'function') {
                        return window.flowcueGetAutoConfigureContext();
                    }
                    return { ok: false, error: 'flowcueGetAutoConfigureContext 尚未加载完成，请稍后重试' };
                })()`,
                true
            );
            return reply(200, ctxData || { ok: false, error: '无法读取批量Reels当前队列' });
        }

        if (req.method === 'POST' && pathname === '/apply-auto-configure') {
            const body = await readJsonBody(req);
            const plans = Array.isArray(body?.plans) ? body.plans : [];
            if (!rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                return reply(503, { ok: false, error: '批量Reels 窗口尚未就绪' });
            }
            const serialized = JSON.stringify(plans);
            const applyRes = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    const plans = ${serialized};
                    if (typeof window.flowcueApplyAutoConfigurePlans === 'function') {
                        return window.flowcueApplyAutoConfigurePlans(plans);
                    }
                    return { ok: false, error: 'flowcueApplyAutoConfigurePlans 尚未加载完成' };
                })()`,
                true
            );
            return reply(200, applyRes || { ok: false, error: '应用自动配装失败' });
        }

        if (req.method === 'POST' && pathname === '/restore-trimmed-subtitles') {
            if (!rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                return reply(503, { ok: false, error: '批量Reels 窗口尚未就绪' });
            }
            const resRestore = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    if (typeof window.flowcueRestoreAllTrimmedSubtitles === 'function') {
                        return window.flowcueRestoreAllTrimmedSubtitles();
                    }
                    return { ok: false, error: 'flowcueRestoreAllTrimmedSubtitles 尚未加载完成' };
                })()`,
                true
            );
            return reply(200, resRestore || { ok: false, error: '恢复开头字幕失败' });
        }

        if (req.method === 'POST' && pathname === '/load-visual-review-folder') {
            const body = await readJsonBody(req);
            const folderPath = body?.folder_path || body?.folderPath || '';
            if (!folderPath) {
                return reply(400, { ok: false, error: '缺少 folder_path' });
            }
            if (!rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                pendingTasks.push({ folder_path: folderPath });
                return reply(200, { ok: true, queued: true, folderPath });
            }
            const result = await injectVisualReviewFolderIntoRenderer(capturedMainWindow, folderPath);
            return reply(200, result);
        }

        if (req.method === 'POST' && pathname === '/visual-review-delete-file') {
            const body = await readJsonBody(req);
            const rawPath = String(body?.filePath || body?.file_path || '').trim();
            if (!rawPath) {
                return reply(400, { ok: false, error: '缺少文件路径 filePath' });
            }
            if (!path.isAbsolute(rawPath) || /^(\\\\|\/\/)/.test(rawPath) || /[\0\r\n]/.test(rawPath) || rawPath.split(/[/\\]+/).includes('..')) {
                return reply(400, { ok: false, error: '非法文件路径' });
            }
            const targetPath = path.resolve(rawPath);
            if (!ALLOWED_VR_FILE_EXTS.has(path.extname(targetPath).toLowerCase())) {
                return reply(403, { ok: false, error: '仅允许删除媒体或审核素材文件' });
            }
            if (!fs.existsSync(targetPath)) {
                return reply(200, { ok: true, alreadyGone: true, deletedPath: targetPath });
            }
            const lstat = fs.lstatSync(targetPath);
            if (!lstat.isFile() || lstat.isSymbolicLink()) {
                return reply(403, { ok: false, error: '仅允许删除普通文件，禁止删除目录或符号链接' });
            }
            let lastErr = null;
            let deleted = false;
            for (let attempt = 0; attempt < 5; attempt++) {
                try {
                    fs.unlinkSync(targetPath);
                    deleted = true;
                    break;
                } catch (err) {
                    lastErr = err;
                    await new Promise((r) => setTimeout(r, 120));
                }
            }
            if (!deleted && electron.shell && typeof electron.shell.trashItem === 'function') {
                try {
                    await electron.shell.trashItem(targetPath);
                    deleted = true;
                } catch (err) {
                    lastErr = err;
                }
            }
            if (!deleted) {
                return reply(500, {
                    ok: false,
                    error: `删除文件失败: ${lastErr ? (lastErr.message || String(lastErr)) : '未知错误'}`,
                });
            }
            return reply(200, { ok: true, deletedPath: targetPath });
        }

        if (req.method === 'POST' && pathname === '/visual-review-defer-file') {
            const body = await readJsonBody(req);
            const rawPath = String(body?.filePath || body?.file_path || '').trim();
            if (!rawPath) {
                return reply(400, { ok: false, error: '缺少文件路径 filePath' });
            }
            if (!path.isAbsolute(rawPath) || /^(\\\\|\/\/)/.test(rawPath) || /[\0\r\n]/.test(rawPath) || rawPath.split(/[/\\]+/).includes('..')) {
                return reply(400, { ok: false, error: '非法文件路径' });
            }
            const targetPath = path.resolve(rawPath);
            if (!ALLOWED_VR_FILE_EXTS.has(path.extname(targetPath).toLowerCase())) {
                return reply(403, { ok: false, error: '仅允许暂缓媒体或审核素材文件' });
            }
            if (!fs.existsSync(targetPath)) {
                return reply(404, { ok: false, error: `文件不存在: ${targetPath}` });
            }
            const lstat = fs.lstatSync(targetPath);
            if (!lstat.isFile() || lstat.isSymbolicLink()) {
                return reply(403, { ok: false, error: '仅允许移动普通文件，禁止移动目录或符号链接' });
            }
            const parentDir = path.dirname(targetPath);
            const deferDir = path.join(parentDir, '暂缓');
            fs.mkdirSync(deferDir, { recursive: true });

            const ext = path.extname(targetPath);
            const baseStem = path.basename(targetPath, ext);
            let destPath = path.join(deferDir, path.basename(targetPath));
            let suffix = 1;
            while (fs.existsSync(destPath) && path.resolve(destPath) !== targetPath) {
                destPath = path.join(deferDir, `${baseStem}_${suffix}${ext}`);
                suffix += 1;
            }

            let moved = false;
            let lastErr = null;
            for (let attempt = 0; attempt < 5; attempt++) {
                try {
                    fs.renameSync(targetPath, destPath);
                    moved = true;
                    break;
                } catch (err) {
                    lastErr = err;
                    await new Promise((r) => setTimeout(r, 120));
                }
            }
            if (!moved) {
                try {
                    fs.copyFileSync(targetPath, destPath);
                    fs.unlinkSync(targetPath);
                    moved = true;
                } catch (err) {
                    lastErr = err;
                }
            }
            if (!moved) {
                return reply(500, {
                    ok: false,
                    error: `移动到暂缓文件夹失败: ${lastErr ? (lastErr.message || String(lastErr)) : '未知错误'}`,
                });
            }
            return reply(200, { ok: true, srcPath: targetPath, destPath, deferDir });
        }

        if (req.method === 'POST' && pathname === '/save-export-titles-presets') {
            const body = await readJsonBody(req);
            const content = String(body?.content ?? '');
            const defaultName = String(body?.defaultName || '批量Reels_标题与覆层预设导出.tsv');
            if (!electron.dialog || typeof electron.dialog.showSaveDialog !== 'function') {
                return reply(500, { ok: false, error: '当前环境不支持保存对话框' });
            }
            const dialogOpts = {
                title: '导出批量Reels标题与覆层预设名称',
                defaultPath: defaultName,
                filters: [
                    { name: '制表符分隔表格 (*.tsv)', extensions: ['tsv'] },
                    { name: '文本文件 (*.txt)', extensions: ['txt'] },
                    { name: 'CSV 表格 (*.csv)', extensions: ['csv'] },
                ],
            };
            const saveRes = (capturedMainWindow && !capturedMainWindow.isDestroyed())
                ? await electron.dialog.showSaveDialog(capturedMainWindow, dialogOpts)
                : await electron.dialog.showSaveDialog(dialogOpts);
            if (saveRes.canceled || !saveRes.filePath) {
                return reply(200, { ok: false, canceled: true });
            }
            let outText = content;
            if (saveRes.filePath.toLowerCase().endsWith('.csv') && !outText.startsWith('\uFEFF')) {
                outText = '\uFEFF' + outText;
            }
            fs.writeFileSync(saveRes.filePath, outText, 'utf8');
            return reply(200, { ok: true, filePath: saveRes.filePath });
        }

        if (req.method === 'POST' && pathname === '/save-export-subtitle-presets') {
            const body = await readJsonBody(req);
            const content = String(body?.content ?? '');
            const defaultName = String(body?.defaultName || 'subtitle_presets.json');
            if (!electron.dialog || typeof electron.dialog.showSaveDialog !== 'function') {
                return reply(500, { ok: false, error: '当前环境不支持保存对话框' });
            }
            const dialogOpts = {
                title: '导出最新字幕预设 (JSON)',
                defaultPath: defaultName,
                filters: [
                    { name: '字幕预设 JSON (*.json)', extensions: ['json'] },
                ],
            };
            const saveRes = (capturedMainWindow && !capturedMainWindow.isDestroyed())
                ? await electron.dialog.showSaveDialog(capturedMainWindow, dialogOpts)
                : await electron.dialog.showSaveDialog(dialogOpts);
            if (saveRes.canceled || !saveRes.filePath) {
                return reply(200, { ok: false, canceled: true });
            }
            fs.writeFileSync(saveRes.filePath, content, 'utf8');
            return reply(200, { ok: true, filePath: saveRes.filePath });
        }

        if (req.method === 'POST' && pathname === '/focus-hwnd') {
            notifyPythonFocusHwnd();
            return reply(200, { ok: true });
        }

        if (req.method === 'POST' && pathname === '/backup-presets') {
            const body = await readJsonBody(req);
            const entries = body && typeof body.entries === 'object' ? body.entries : {};
            syncAndBackupPresetFiles(entries);
            return reply(200, { ok: true, primary: PRESET_FILE_PRIMARY, backup: PRESET_FILE_BACKUP });
        }

        if (req.method === 'POST' && pathname === '/focus-reels') {
            if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                await activateBatchReelsInRenderer(capturedMainWindow);
                notifyPythonFocusHwnd();
            }
            return reply(200, { ok: true });
        }

        if (req.method === 'POST' && pathname === '/toggle-header') {
            if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                const embedded = await capturedMainWindow.webContents.executeJavaScript(
                    `(() => {
                        document.body.classList.toggle('flowcue-embedded');
                        if (typeof reelsPreviewZoom === 'function') setTimeout(() => reelsPreviewZoom('fit'), 100);
                        return document.body.classList.contains('flowcue-embedded');
                    })()`,
                    true
                );
                return reply(200, { ok: true, embedded });
            }
            return reply(200, { ok: false });
        }

        if (req.method === 'POST' && pathname === '/fit-preview') {
            if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                await capturedMainWindow.webContents.executeJavaScript(
                    `(() => { if (typeof reelsPreviewZoom === 'function') reelsPreviewZoom('fit'); return true; })()`,
                    true
                );
            }
            return reply(200, { ok: true });
        }

        if (req.method === 'POST' && pathname === '/open-export-titles-presets') {
            if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                await capturedMainWindow.webContents.executeJavaScript(
                    `(() => {
                        if (typeof window.flowcueOpenExportTitlesAndPresetsModal === 'function') {
                            window.flowcueOpenExportTitlesAndPresetsModal();
                            return true;
                        }
                        return false;
                    })()`,
                    true
                );
            }
            return reply(200, { ok: true });
        }

        if (req.method === 'POST' && pathname === '/open-random-subtitle-assign') {
            if (capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                await capturedMainWindow.webContents.executeJavaScript(
                    `(() => {
                        if (typeof window.flowcueOpenRandomSubtitleAssignModal === 'function') {
                            window.flowcueOpenRandomSubtitleAssignModal();
                            return true;
                        }
                        return false;
                    })()`,
                    true
                );
            }
            return reply(200, { ok: true });
        }

        if (req.method === 'POST' && pathname === '/devtools') {
            if (capturedMainWindow && !capturedMainWindow.isDestroyed() && capturedMainWindow._openDevToolsManual) {
                capturedMainWindow._openDevToolsManual();
            }
            return reply(200, { ok: true });
        }

        if (req.method === 'POST' && pathname === '/sync-keys') {
            const body = await readJsonBody(req);
            const rawGladia = Array.isArray(body?.gladia_keys)
                ? body.gladia_keys
                : (Array.isArray(body?.gladia_api_keys) ? body.gladia_api_keys : []);
            const incomingGladia = [...new Set(rawGladia.map(k => String(k || '').trim()).filter(Boolean))];
            if (incomingGladia.length === 0) {
                return reply(200, { ok: true, syncedCount: 0 });
            }

            let syncedViaMain = false;
            let finalPrimary = 'gladia';
            let totalGladiaKeys = incomingGladia.length;

            // 优先直接调用 VideoKit 主进程 settingsService（写入 transcription_providers.json 与 gladia_keys.json，
            // 保留用户已配置的 Deepgram / Groq Key，仅在当前主服务无可用 Key 时自动将首选切到 gladia）
            try {
                const settingsModPath = path.join(VIDEOKIT_ROOT, 'electron', 'services', 'settings.js');
                if (safeExistsSync(settingsModPath)) {
                    const vkSettings = require(settingsModPath);
                    if (typeof vkSettings.loadTranscriptionProviders === 'function' && typeof vkSettings.saveTranscriptionProviders === 'function') {
                        const existing = vkSettings.loadTranscriptionProviders() || {};
                        const existingGladia = Array.isArray(existing?.providers?.gladia?.keys) ? existing.providers.gladia.keys : [];
                        const mergedGladia = [...new Set([...incomingGladia, ...existingGladia].map(k => String(k || '').trim()).filter(Boolean))];
                        const curPrimary = String(existing?.primary || '').trim();
                        const curPrimaryKeys = Array.isArray(existing?.providers?.[curPrimary]?.keys) ? existing.providers[curPrimary].keys : [];
                        finalPrimary = (curPrimary && curPrimaryKeys.length > 0) ? curPrimary : 'gladia';
                        vkSettings.saveTranscriptionProviders({
                            primary: finalPrimary,
                            gladia_keys: mergedGladia,
                        });
                        totalGladiaKeys = mergedGladia.length;
                        syncedViaMain = true;
                    } else if (typeof vkSettings.saveGladiaKeys === 'function') {
                        const existing = typeof vkSettings.loadGladiaKeys === 'function' ? (vkSettings.loadGladiaKeys()?.keys || []) : [];
                        const mergedGladia = [...new Set([...incomingGladia, ...existing].map(k => String(k || '').trim()).filter(Boolean))];
                        vkSettings.saveGladiaKeys({ keys: mergedGladia });
                        totalGladiaKeys = mergedGladia.length;
                        syncedViaMain = true;
                    }
                }
            } catch (syncErr) {
                console.warn('[FlowCue-Reels] main settingsService sync-keys warning:', syncErr && syncErr.message);
            }

            // 兜底：通过渲染进程调用 VideoKit 真实的 settings/transcription-providers 与 settings/gladia-keys 接口
            if (!syncedViaMain && capturedMainWindow && !capturedMainWindow.isDestroyed()) {
                const keysJson = JSON.stringify(incomingGladia);
                await capturedMainWindow.webContents.executeJavaScript(
                    `(async () => {
                        const incoming = ${keysJson};
                        if (window.electronAPI && window.electronAPI.apiCall) {
                            try {
                                const cur = await window.electronAPI.apiCall('settings/transcription-providers', { _method: 'GET' });
                                const existingGladia = Array.isArray(cur?.providers?.gladia?.editableKeys) ? cur.providers.gladia.editableKeys : [];
                                const merged = [...new Set([...incoming, ...existingGladia])];
                                const curPrimary = cur?.primary || '';
                                const curPrimaryCount = Number(cur?.providers?.[curPrimary]?.keyCount || 0);
                                const primary = (curPrimary && curPrimaryCount > 0) ? curPrimary : 'gladia';
                                await window.electronAPI.apiCall('settings/transcription-providers', { primary, gladia_keys: merged });
                                return true;
                            } catch (_) {
                                await window.electronAPI.apiCall('settings/gladia-keys', { keys: incoming });
                                return true;
                            }
                        }
                        return false;
                    })()`,
                    true
                );
            }
            console.log(`[FlowCue-Reels] 已同步 Gladia 转录 Key 至批量Reels（共 ${totalGladiaKeys} 个，首选引擎=${finalPrimary}）`);
            return reply(200, { ok: true, syncedCount: totalGladiaKeys, primary: finalPrimary });
        }

        if (req.method === 'POST' && pathname === '/sync-archived-tasks') {
            const body = await readJsonBody(req);
            const items = Array.isArray(body?.items)
                ? body.items
                : (Array.isArray(body?.tasks) ? body.tasks : []);
            if (!pageActivated || !rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                return reply(200, { ok: false, notReady: true });
            }

            // 1. 先检查当前队列中的所有任务，将本地磁盘上已被删除项目文件夹/视频文件的任务自动移除
            const currentTaskPaths = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    const tasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
                    return tasks.map(t => ({
                        id: String(t?.id || ''),
                        videoPath: String(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || ''),
                    }));
                })()`,
                true
            );

            const missingIds = [];
            const missingNormPaths = [];
            const normNodePath = (p) => String(p || '').replace(/\\/g, '/').trim().toLowerCase();
            if (Array.isArray(currentTaskPaths)) {
                for (const tInfo of currentTaskPaths) {
                    const vp = String(tInfo?.videoPath || '').trim();
                    if (vp && !fs.existsSync(vp)) {
                        missingIds.push(String(tInfo.id || ''));
                        missingNormPaths.push(normNodePath(vp));
                    }
                }
            }

            const preSyncInfo = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    const normPath = (p) => String(p || '').replace(/\\\\/g, '/').trim().toLowerCase();
                    const missIds = new Set(${JSON.stringify(missingIds)});
                    const missPaths = new Set(${JSON.stringify(missingNormPaths)});
                    let prunedCount = 0;

                    if (missIds.size > 0 || missPaths.size > 0) {
                        if (Array.isArray(window._reelsState?.tasks)) {
                            const before = window._reelsState.tasks.length;
                            window._reelsState.tasks = window._reelsState.tasks.filter(t => {
                                const vp = normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || '');
                                return !missIds.has(String(t?.id || '')) && !(vp && missPaths.has(vp));
                            });
                            prunedCount = before - window._reelsState.tasks.length;
                            if (window._reelsState.selectedIdx >= window._reelsState.tasks.length) {
                                window._reelsState.selectedIdx = window._reelsState.tasks.length - 1;
                            }
                        }
                        try {
                            if (typeof _batchTableState === 'object' && Array.isArray(_batchTableState?.tabs)) {
                                for (const tab of _batchTableState.tabs) {
                                    if (Array.isArray(tab?.tasks)) {
                                        tab.tasks = tab.tasks.filter(t => {
                                            const vp = normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || '');
                                            return !missIds.has(String(t?.id || '')) && !(vp && missPaths.has(vp));
                                        });
                                    }
                                }
                            }
                        } catch (_) {}
                    }

                    let dismissed = [];
                    try {
                        dismissed = JSON.parse(localStorage.getItem('flowcue_dismissed_archive_paths') || '[]');
                        if (!Array.isArray(dismissed)) dismissed = [];
                    } catch (_) { dismissed = []; }

                    const existingNormPaths = (Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [])
                        .map(t => normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || ''))
                        .filter(Boolean);

                    if (prunedCount > 0) {
                        if (typeof _renderTaskList === 'function') { try { _renderTaskList(); } catch (_) {} }
                        if (typeof _renderBatchTable === 'function') { try { _renderBatchTable(); } catch (_) {} }
                        if (typeof _batchAutoSave === 'function') { try { _batchAutoSave({ skipSync: true }); } catch (_) {} }
                        if (typeof window.__flowcueBackupStorageNow === 'function') { try { window.__flowcueBackupStorageNow(); } catch (_) {} }
                    }

                    return { prunedCount, dismissed, existingNormPaths };
                })()`,
                true
            );

            const dismissedSet = new Set(Array.isArray(preSyncInfo?.dismissed) ? preSyncInfo.dismissed : []);
            const existingSet = new Set(Array.isArray(preSyncInfo?.existingNormPaths) ? preSyncInfo.existingNormPaths : []);

            // 2. 自动补齐本地项目文件夹中存在存档、但尚未在批量Reels队列中（且未被用户手动清空）的任务
            const toAdd = [];
            for (const item of items) {
                const vp = String(item?.video_path || '').trim();
                const sp = String(item?.srt_path || '').trim();
                if (!vp || !sp || !fs.existsSync(vp) || !fs.existsSync(sp)) continue;
                const normVp = normNodePath(vp);
                if (existingSet.has(normVp) || dismissedSet.has(normVp)) continue;
                toAdd.push({ ...item, skip_if_exists: true, _silentToast: true });
                existingSet.add(normVp);
            }
            let addedCount = 0;
            if (toAdd.length > 0) {
                const batchRes = await injectTaskBatchIntoRenderer(capturedMainWindow, toAdd, { silentToast: true });
                const listRes = Array.isArray(batchRes?.results) ? batchRes.results : [];
                addedCount = listRes.filter(r => r && r.ok && !r.skippedExisting).length;
            }

            const totalTasks = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    if (typeof _batchAutoSave === 'function') { try { _batchAutoSave({ skipSync: true }); } catch (_) {} }
                    if (typeof window.__flowcueBackupStorageNow === 'function') { try { window.__flowcueBackupStorageNow(); } catch (_) {} }
                    return window._reelsState?.tasks?.length || 0;
                })()`,
                true
            );

            return reply(200, {
                ok: true,
                prunedCount: preSyncInfo?.prunedCount || 0,
                addedCount,
                totalTasks,
            });
        }

        if (req.method === 'POST' && pathname === '/clear-all-tasks') {
            const body = await readJsonBody(req);
            const extraPaths = Array.isArray(body?.archive_paths) ? body.archive_paths : [];
            if (!pageActivated || !rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                return reply(200, { ok: false, notReady: true });
            }
            const clearRes = await capturedMainWindow.webContents.executeJavaScript(
                `(() => {
                    const normPath = (p) => String(p || '').replace(/\\\\/g, '/').trim().toLowerCase();
                    let dismissed = [];
                    try {
                        dismissed = JSON.parse(localStorage.getItem('flowcue_dismissed_archive_paths') || '[]');
                        if (!Array.isArray(dismissed)) dismissed = [];
                    } catch (_) { dismissed = []; }
                    const dSet = new Set(dismissed.map(normPath).filter(Boolean));

                    const curTasks = Array.isArray(window._reelsState?.tasks) ? window._reelsState.tasks : [];
                    const removedCount = curTasks.length;
                    for (const t of curTasks) {
                        const vp = normPath(t?.videoPath || t?.bgPath || t?.autoEditProject?.outputPath || '');
                        if (vp) dSet.add(vp);
                    }
                    const extra = ${JSON.stringify(extraPaths)};
                    if (Array.isArray(extra)) {
                        for (const p of extra) {
                            const np = normPath(p);
                            if (np) dSet.add(np);
                        }
                    }
                    localStorage.setItem('flowcue_dismissed_archive_paths', JSON.stringify(Array.from(dSet)));

                    if (window._reelsState) {
                        window._reelsState.tasks = [];
                        window._reelsState.selectedIdx = -1;
                    }
                    try {
                        if (typeof _batchTableState === 'object' && Array.isArray(_batchTableState?.tabs)) {
                            for (const tab of _batchTableState.tabs) {
                                if (Array.isArray(tab?.tasks)) tab.tasks = [];
                                if (tab?.selectedIndices && typeof tab.selectedIndices.clear === 'function') {
                                    tab.selectedIndices.clear();
                                }
                            }
                        }
                    } catch (_) {}

                    if (typeof _renderTaskList === 'function') { try { _renderTaskList(); } catch (_) {} }
                    if (typeof _renderBatchTable === 'function') { try { _renderBatchTable(); } catch (_) {} }
                    if (typeof reelsUpdatePreview === 'function') { try { reelsUpdatePreview(true); } catch (_) {} }
                    if (typeof _batchAutoSave === 'function') { try { _batchAutoSave({ skipSync: true }); } catch (_) {} }
                    if (typeof window.__flowcueBackupStorageNow === 'function') { try { window.__flowcueBackupStorageNow(); } catch (_) {} }
                    if (typeof showToast === 'function') {
                        showToast('🗑️ 已手动清空批量Reels中的所有任务', 'info', 3500);
                    }
                    return { ok: true, removedCount };
                })()`,
                true
            );
            return reply(200, clearRes || { ok: true });
        }

        if (req.method === 'POST' && pathname === '/load-task') {
            const body = await readJsonBody(req);
            if (!pageActivated || !rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                pendingTasks.push(body);
                return reply(200, { ok: true, queued: true });
            }
            const result = await injectFlowCueTaskIntoRenderer(capturedMainWindow, body);
            return reply(200, result);
        }

        if (req.method === 'POST' && pathname === '/load-tasks-batch') {
            const body = await readJsonBody(req);
            const items = Array.isArray(body?.tasks) ? body.tasks : [];
            if (!pageActivated || !rendererReady || !capturedMainWindow || capturedMainWindow.isDestroyed()) {
                pendingTasks.push({ _batchItems: items });
                return reply(200, { ok: true, queued: true, count: items.length });
            }
            const batchRes = await injectTaskBatchIntoRenderer(capturedMainWindow, items);
            return reply(200, batchRes);
        }

        return reply(404, { ok: false, error: 'Unknown endpoint' });
    } catch (err) {
        const code = err && Number.isInteger(err.statusCode) ? err.statusCode : 500;
        return reply(code, { ok: false, error: String(err.message || err) });
    }
});

ctrlServer.listen(CTRL_PORT, '127.0.0.1', () => {
    console.log(`[FlowCue-Reels] Control server listening on http://127.0.0.1:${CTRL_PORT}`);
});

// 3.9 预加载并热修补 VideoKit 主进程服务（FFmpeg 核显 QSV/多核线程优化、local-media:// 覆层资产修复、预设快照合并保护）
(function patchVideokitMainServices() {
    // 3.9.0a 加固 Electron local-media:// 协议处理器：使用 cancel-safe 可销毁流，防止快速切任务/寻址中断导致 FD 泄漏或解码报错
    try {
        const proto = electron && electron.protocol;
        if (proto && typeof proto.handle === 'function' && !proto.__flowcueLocalMediaHardened) {
            const origProtoHandle = proto.handle.bind(proto);
            const HARDENED_ALLOWED_EXTS = new Set([
                '.mp4', '.webm', '.mkv', '.avi', '.mov', '.flv', '.3gp', '.m4v', '.wmv', '.ts',
                '.wav', '.mp3', '.m4a', '.aac', '.flac', '.ogg', '.opus', '.wma', '.aiff', '.aif', '.amr',
                '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.svg', '.ico', '.tiff', '.tif', '.avif',
                '.json', '.txt', '.srt', '.vtt', '.fcpxml', '.xml', '.drt', '.zip',
                '.ttf', '.otf', '.woff', '.woff2',
            ]);
            const HARDENED_MIME = {
                '.mp4': 'video/mp4', '.webm': 'video/webm', '.mkv': 'video/x-matroska',
                '.avi': 'video/x-msvideo', '.mov': 'video/quicktime', '.flv': 'video/x-flv', '.3gp': 'video/3gpp',
                '.m4v': 'video/mp4', '.wmv': 'video/x-ms-wmv', '.ts': 'video/mp2t',
                '.wav': 'audio/wav', '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4',
                '.aac': 'audio/aac', '.flac': 'audio/flac', '.ogg': 'audio/ogg', '.opus': 'audio/ogg',
                '.wma': 'audio/x-ms-wma', '.aiff': 'audio/aiff', '.aif': 'audio/aiff', '.amr': 'audio/amr',
                '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                '.webp': 'image/webp', '.gif': 'image/gif', '.bmp': 'image/bmp',
                '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.tiff': 'image/tiff', '.tif': 'image/tiff', '.avif': 'image/avif',
                '.json': 'application/json', '.txt': 'text/plain; charset=utf-8',
                '.srt': 'application/x-subrip', '.vtt': 'text/vtt', '.xml': 'application/xml',
                '.ttf': 'font/ttf', '.otf': 'font/otf', '.woff': 'font/woff', '.woff2': 'font/woff2',
            };
            const createHardenedLocalMediaHandler = () => async (request) => {
                let resolved = '';
                try {
                    const afterScheme = String(request.url || '').replace(/^local-media:\/\//i, '');
                    const cleanPath = afterScheme.split('?')[0].split('#')[0];
                    let filePath;
                    try {
                        filePath = decodeURIComponent(cleanPath);
                    } catch (_) {
                        filePath = cleanPath;
                    }
                    if (process.platform === 'win32' && filePath.startsWith('/') && /^\/[A-Za-z]:/.test(filePath)) {
                        filePath = filePath.substring(1);
                    }
                    resolved = path.resolve(filePath);
                    const ext = path.extname(resolved).toLowerCase();
                    if (!HARDENED_ALLOWED_EXTS.has(ext)) {
                        return new Response('Access Denied', { status: 403 });
                    }
                    if (!fs.existsSync(resolved) || !fs.statSync(resolved).isFile()) {
                        return new Response('Not Found', { status: 404 });
                    }
                    const stat = fs.statSync(resolved);
                    const size = stat.size;
                    const baseHeaders = {
                        'Content-Type': HARDENED_MIME[ext] || 'application/octet-stream',
                        'Accept-Ranges': 'bytes',
                        'Access-Control-Allow-Origin': '*',
                        'Access-Control-Allow-Methods': 'GET, OPTIONS, HEAD',
                        'Access-Control-Allow-Headers': '*',
                        'Cache-Control': 'no-cache',
                    };
                    if (request.method === 'OPTIONS') {
                        return new Response(null, { status: 204, headers: baseHeaders });
                    }
                    const rangeHeader = request.headers.get('range');
                    let start = 0;
                    let end = Math.max(0, size - 1);
                    let status = 200;
                    if (rangeHeader) {
                        const match = /^bytes=(\d*)-(\d*)$/i.exec(rangeHeader.trim());
                        if (!match) {
                            return new Response(null, { status: 416, headers: { ...baseHeaders, 'Content-Range': `bytes */${size}` } });
                        }
                        if (match[1] === '' && match[2] !== '') {
                            const suffixLength = Math.min(size, parseInt(match[2], 10));
                            start = Math.max(0, size - suffixLength);
                        } else {
                            start = parseInt(match[1] || '0', 10);
                            if (match[2] !== '') end = Math.min(end, parseInt(match[2], 10));
                        }
                        if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start > end || start >= size) {
                            return new Response(null, { status: 416, headers: { ...baseHeaders, 'Content-Range': `bytes */${size}` } });
                        }
                        status = 206;
                    }
                    const contentLength = Math.max(0, end - start + 1);
                    const headers = { ...baseHeaders, 'Content-Length': String(contentLength) };
                    if (status === 206) headers['Content-Range'] = `bytes ${start}-${end}/${size}`;
                    if (request.method === 'HEAD') return new Response(null, { status, headers });

                    const nodeStream = fs.createReadStream(resolved, { start, end });
                    let closed = false;
                    const webStream = new ReadableStream({
                        start(controller) {
                            const cleanup = () => {
                                nodeStream.removeListener('data', onData);
                                nodeStream.removeListener('end', onEnd);
                                nodeStream.removeListener('error', onErr);
                            };
                            const onData = (chunk) => {
                                if (closed) return;
                                try {
                                    controller.enqueue(chunk);
                                    if (controller.desiredSize !== null && controller.desiredSize <= 0) {
                                        nodeStream.pause();
                                    }
                                } catch (_) {
                                    closed = true;
                                    cleanup();
                                    try { nodeStream.destroy(); } catch (__) {}
                                }
                            };
                            const onEnd = () => {
                                if (closed) return;
                                closed = true;
                                cleanup();
                                try { controller.close(); } catch (_) {}
                            };
                            const onErr = () => {
                                if (closed) return;
                                closed = true;
                                cleanup();
                                try { controller.close(); } catch (_) {}
                            };
                            nodeStream.on('data', onData);
                            nodeStream.on('end', onEnd);
                            nodeStream.on('error', onErr);
                        },
                        pull() {
                            if (!closed) {
                                try { nodeStream.resume(); } catch (_) {}
                            }
                        },
                        cancel() {
                            closed = true;
                            try { nodeStream.destroy(); } catch (_) {}
                        },
                    });
                    return new Response(webStream, { status, headers });
                } catch (e) {
                    console.error('[local-media] Hardened handler error:', e && e.message, 'File:', resolved);
                    return new Response('Internal Error', { status: 500 });
                }
            };
            proto.handle = function (scheme, handler) {
                if (String(scheme || '').toLowerCase() === 'local-media') {
                    return origProtoHandle(scheme, createHardenedLocalMediaHandler());
                }
                return origProtoHandle(scheme, handler);
            };
            proto.__flowcueLocalMediaHardened = true;
        }
    } catch (e) {
        console.warn('[FlowCue-Reels] patch local-media protocol warning:', e.message);
    }

    // 3.9.0 优先安装 FFmpeg 硬件编码与多核切片线程优化钩子（必须在 require VideoKit 任何使用 child_process 的模块前执行）
    try {
        const optimizerPath = path.join(__dirname, 'reels_ffmpeg_optimizer.js');
        if (safeExistsSync(optimizerPath)) {
            const optimizer = require(optimizerPath);
            if (typeof optimizer.installFfmpegOptimizer === 'function') {
                optimizer.installFfmpegOptimizer();
            }
            const rawvideoModPath = path.join(VIDEOKIT_ROOT, 'electron', 'services', 'ffmpeg-rawvideo.js');
            if (safeExistsSync(rawvideoModPath) && typeof optimizer.patchWysiwygRawvideoService === 'function') {
                const rawvideoMod = require(rawvideoModPath);
                optimizer.patchWysiwygRawvideoService(rawvideoMod);
            }
        }
    } catch (e) {
        console.warn('[FlowCue-Reels] patch ffmpeg optimizer warning:', e.message);
    }

    try {
        const pkgModPath = path.join(VIDEOKIT_ROOT, 'electron', 'services', 'overlayPresetPackage.js');
        if (safeExistsSync(pkgModPath)) {
            const { pathToFileURL } = require('url');
            const pkgMod = require(pkgModPath);
            const normalizeLayersForSave = (presetObj) => {
                if (!presetObj || typeof presetObj !== 'object') return presetObj;
                const cloned = JSON.parse(JSON.stringify(presetObj));
                if (Array.isArray(cloned.layers)) {
                    for (const layer of cloned.layers) {
                        if (layer && typeof layer.content === 'string' && /^local-media:\/\//i.test(layer.content)) {
                            const hashIdx = layer.content.indexOf('#');
                            const clean = hashIdx !== -1 ? layer.content.slice(0, hashIdx) : layer.content;
                            layer.content = clean.replace(/^local-media:/i, 'file:');
                        }
                    }
                }
                return cloned;
            };
            if (typeof pkgMod.savePresetAssets === 'function') {
                const origSave = pkgMod.savePresetAssets;
                pkgMod.savePresetAssets = async function (opts = {}) {
                    const nextOpts = { ...opts, preset: normalizeLayersForSave(opts.preset) };
                    return origSave.call(this, nextOpts);
                };
            }
            if (typeof pkgMod.exportPackage === 'function') {
                const origExport = pkgMod.exportPackage;
                pkgMod.exportPackage = async function (opts = {}) {
                    const nextPresets = {};
                    if (opts.presets && typeof opts.presets === 'object') {
                        for (const [k, v] of Object.entries(opts.presets)) {
                            nextPresets[k] = normalizeLayersForSave(v);
                        }
                    }
                    return origExport.call(this, { ...opts, presets: nextPresets });
                };
            }
        }
    } catch (e) {
        console.warn('[FlowCue-Reels] patch overlayPresetPackage warning:', e.message);
    }

    try {
        const storeModPath = path.join(VIDEOKIT_ROOT, 'electron', 'services', 'persistentPresetStore.js');
        if (safeExistsSync(storeModPath)) {
            const storeMod = require(storeModPath);
            if (typeof storeMod.writeSnapshot === 'function') {
                const origWrite = storeMod.writeSnapshot;
                storeMod.writeSnapshot = function (values) {
                    let toWrite = values;
                    // 「视觉审核」工作台与批量 Reels 共用同一份预设文件，但它不是编辑预设的地方，
                    // 其页面里的预设可能不完整：只允许它补充新键 / 新预设，绝不覆盖或删除磁盘上已有的预设
                    if (WORKBENCH_MODE === 'visual-review' && values && typeof values === 'object'
                        && typeof storeMod.mergeSnapshots === 'function' && typeof storeMod.getPresetFilePath === 'function') {
                        try {
                            const onDisk = readPresetSnapshotFile(storeMod.getPresetFilePath());
                            toWrite = storeMod.mergeSnapshots(values, onDisk);
                        } catch (_) {}
                    }
                    const res = origWrite.call(this, toWrite);
                    try {
                        if (toWrite && typeof toWrite === 'object') {
                            syncAndBackupPresetFiles(toWrite);
                        }
                    } catch (_) {}
                    return res;
                };
            }
            if (typeof storeMod.hydrate === 'function') {
                const origHydrate = storeMod.hydrate;
                storeMod.hydrate = function (currentValues) {
                    const res = origHydrate.call(this, currentValues);
                    try {
                        const full = (res && typeof res === 'object') ? res : (currentValues || {});
                        const synced = syncAndBackupPresetFiles(full);
                        // 必须返回「完整」的预设集合给页面恢复 localStorage：
                        // 旧版本这里只返回白名单键，导致字幕预设、水印预设等在重启后无法从磁盘恢复而丢失
                        return { ...synced, ...full, ...pickDictKeys(synced) };
                    } catch (_) {
                        return res;
                    }
                };
            }
        }
    } catch (e) {
        console.warn('[FlowCue-Reels] patch persistentPresetStore warning:', e.message);
    }
})();

// 4. 加载 VideoKit 原生 Electron 主进程（包含全部 80+ IPC 与 FFmpeg/WebCodecs 管线）
require(path.join(VIDEOKIT_ROOT, 'electron', 'main.js'));
