/* eslint-disable @typescript-eslint/no-var-requires */
const { app, BrowserWindow, dialog, ipcMain, screen, shell } = require('electron');
const crypto = require('crypto');
const path = require('path');
const fs = require('fs');
const http = require('http');
const { spawn } = require('child_process');

const CORE_PORT = Number(process.env.FLOWCUE_CORE_PORT || 18190);
const WS_PORT = Number(process.env.FLOWCUE_WS_PORT || 18188);
const BACKEND_URL = `http://127.0.0.1:${CORE_PORT}`;
const DEV_URL = process.env.FLOWCUE_V3_DEV_URL || '';

let mainWindow = null;
let backendProc = null;
let backendOwned = false;
let activeCoreToken = '';

function isSafeExternalUrl(raw) {
  try {
    const u = new URL(String(raw || '').trim());
    if (u.protocol === 'https:') return true;
    if (u.protocol === 'http:' && (u.hostname === '127.0.0.1' || u.hostname === 'localhost')) return true;
    return false;
  } catch {
    return false;
  }
}

function isAllowedNavigationUrl(raw) {
  try {
    const u = new URL(String(raw || '').trim());
    const allowedOrigins = new Set([
      `http://127.0.0.1:${CORE_PORT}`,
      `http://localhost:${CORE_PORT}`,
    ]);
    if (DEV_URL) {
      try {
        allowedOrigins.add(new URL(DEV_URL).origin);
      } catch {
        // ignore invalid DEV_URL
      }
    }
    if (allowedOrigins.has(u.origin)) return true;
    if (u.protocol === 'file:') {
      const indexHtml = path.resolve(__dirname, '..', 'dist', 'index.html').toLowerCase().replace(/\\/g, '/');
      const targetPath = decodeURIComponent(u.pathname).replace(/^\/([a-zA-Z]:)/, '$1').toLowerCase();
      return targetPath === indexHtml;
    }
    return false;
  } catch {
    return false;
  }
}

// Enforce single instance so double-clicking Desktop icon brings existing window to front
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });
}

// Enable hardware-accelerated video decoding & smooth GPU compositing on Intel iGPU
app.commandLine.appendSwitch('enable-accelerated-video-decode');
app.commandLine.appendSwitch('ignore-gpu-blocklist');
app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required');

function checkHealthOnce(timeoutMs = 1200) {
  return new Promise((resolve) => {
    const req = http.get(`${BACKEND_URL}/api/health`, { timeout: timeoutMs }, (res) => {
      let body = '';
      res.on('data', (chunk) => { body += chunk; });
      res.on('end', () => {
        try {
          const j = JSON.parse(body);
          resolve(Boolean(res.statusCode === 200 && j && j.ok));
        } catch {
          resolve(false);
        }
      });
    });
    req.on('error', () => resolve(false));
    req.on('timeout', () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function waitForBackendReady(maxWaitMs = 20000) {
  const start = Date.now();
  while (Date.now() - start < maxWaitMs) {
    if (await checkHealthOnce(900)) return true;
    await new Promise((r) => setTimeout(r, 300));
  }
  return false;
}

function resolvePythonExe() {
  if (process.env.FLOWCUE_PYTHON && fs.existsSync(process.env.FLOWCUE_PYTHON)) {
    return process.env.FLOWCUE_PYTHON;
  }
  const localApp = process.env.LOCALAPPDATA || '';
  const candidates = [
    path.join(localApp, 'Programs', 'Python', 'Python313', 'python.exe'),
    path.join(localApp, 'Programs', 'Python', 'Python312', 'python.exe'),
    path.join(localApp, 'Programs', 'Python', 'Python311', 'python.exe'),
  ];
  for (const c of candidates) {
    if (c && fs.existsSync(c)) return c;
  }
  return 'python';
}

async function ensureBackendRunning() {
  if (await checkHealthOnce(700)) {
    console.log(`[FlowCue-V3] Reusing running FlowCue-Core at ${BACKEND_URL}`);
    return true;
  }

  const repoRoot = path.resolve(__dirname, '..', '..');
  const packagedCore = path.join(process.resourcesPath || '', 'FlowCue-Core', 'FlowCue-Core.exe');

  let cmd;
  let args;
  let cwd;
  if (fs.existsSync(packagedCore)) {
    cmd = packagedCore;
    args = ['--port', String(CORE_PORT), '--ws-port', String(WS_PORT)];
    cwd = path.dirname(packagedCore);
  } else {
    cmd = resolvePythonExe();
    args = ['-m', 'backend.server', '--port', String(CORE_PORT), '--ws-port', String(WS_PORT)];
    cwd = repoRoot;
  }

  activeCoreToken = crypto.randomBytes(32).toString('hex');
  console.log(`[FlowCue-V3] Spawning FlowCue-Core: ${cmd} ${args.join(' ')}`);
  backendProc = spawn(cmd, args, {
    cwd,
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, PYTHONUTF8: '1', FLOWCUE_CORE_TOKEN: activeCoreToken },
  });
  backendOwned = true;

  backendProc.stdout?.on('data', (d) => {
    process.stdout.write(`[Core] ${d.toString()}`);
  });
  backendProc.stderr?.on('data', (d) => {
    process.stderr.write(`[Core] ${d.toString()}`);
  });
  backendProc.on('exit', (code) => {
    console.log(`[FlowCue-V3] FlowCue-Core exited (code=${code})`);
    backendProc = null;
  });

  return waitForBackendReady(20000);
}

function stopOwnedBackend() {
  if (!backendOwned || !backendProc) return;
  try {
    const pid = backendProc.pid;
    backendProc = null;
    if (process.platform === 'win32' && pid) {
      spawn('taskkill', ['/F', '/T', '/PID', String(pid)], { windowsHide: true });
    } else if (pid) {
      process.kill(pid, 'SIGTERM');
    }
  } catch {
    // ignore
  }
}

function createWindow(backendReady = false) {
  const iconPath = path.resolve(__dirname, '..', '..', 'logo.ico');
  mainWindow = new BrowserWindow({
    width: 1460,
    height: 920,
    minWidth: 1120,
    minHeight: 700,
    title: 'FlowCue v3.0',
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    backgroundColor: '#f7f8fc',
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternalUrl(url)) {
      shell.openExternal(url).catch(() => {});
    }
    return { action: 'deny' };
  });

  mainWindow.webContents.on('will-navigate', (event, targetUrl) => {
    if (!isAllowedNavigationUrl(targetUrl)) {
      event.preventDefault();
    }
  });

  const indexHtml = path.join(__dirname, '..', 'dist', 'index.html');
  if (DEV_URL) {
    mainWindow.loadURL(DEV_URL);
  } else if (backendReady && fs.existsSync(indexHtml)) {
    mainWindow.loadURL(BACKEND_URL);
  } else {
    mainWindow.loadFile(indexHtml);
  }

  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

ipcMain.handle('flowcue:get-backend-url', () => BACKEND_URL);
ipcMain.handle('flowcue:get-core-token', () => activeCoreToken);

ipcMain.handle('flowcue:pick-folder', async (_ev, opts = {}) => {
  const res = await dialog.showOpenDialog(mainWindow || undefined, {
    title: opts.title || '选择文件夹',
    defaultPath: opts.defaultPath || undefined,
    properties: opts.multi ? ['openDirectory', 'multiSelections'] : ['openDirectory'],
  });
  if (res.canceled) return [];
  return res.filePaths || [];
});

ipcMain.handle('flowcue:pick-files', async (_ev, opts = {}) => {
  const res = await dialog.showOpenDialog(mainWindow || undefined, {
    title: opts.title || '选择文件',
    defaultPath: opts.defaultPath || undefined,
    filters: opts.filters || undefined,
    properties: opts.multi ? ['openFile', 'multiSelections'] : ['openFile'],
  });
  if (res.canceled) return [];
  return res.filePaths || [];
});

ipcMain.handle('flowcue:reveal-path', async (_ev, targetPath) => {
  const raw = String(targetPath || '').trim();
  if (!raw || raw.includes('\0')) return false;
  if (raw.startsWith('\\\\') || raw.startsWith('//')) return false;
  if (!path.isAbsolute(raw)) return false;
  try {
    const resolved = path.resolve(raw);
    if (!fs.existsSync(resolved)) return false;
    if (fs.statSync(resolved).isDirectory()) {
      await shell.openPath(resolved);
    } else {
      shell.showItemInFolder(resolved);
    }
    return true;
  } catch {
    return false;
  }
});

ipcMain.handle('flowcue:set-zoom-factor', (_ev, factor) => {
  const f = Number(factor);
  if (!Number.isFinite(f)) return 1.0;
  const clamped = Math.max(0.65, Math.min(1.75, f));
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.setZoomFactor(clamped);
  }
  return clamped;
});

ipcMain.handle('flowcue:open-external', async (_ev, url) => {
  const s = String(url || '').trim();
  if (!isSafeExternalUrl(s)) return false;
  try {
    await shell.openExternal(s);
    return true;
  } catch {
    return false;
  }
});

ipcMain.handle('flowcue:get-window-hwnd', () => {
  if (!mainWindow || mainWindow.isDestroyed()) return 0;
  try {
    const buf = mainWindow.getNativeWindowHandle();
    if (!buf || !buf.length) return 0;
    return buf.length >= 8 ? Number(buf.readBigUInt64LE(0)) : buf.readUInt32LE(0);
  } catch {
    return 0;
  }
});

ipcMain.handle('flowcue:get-window-scale', () => {
  if (!mainWindow || mainWindow.isDestroyed()) return 1;
  try {
    return screen.getDisplayMatching(mainWindow.getBounds()).scaleFactor || 1;
  } catch {
    return 1;
  }
});

ipcMain.handle('flowcue:save-text-file', async (_ev, opts = {}) => {
  try {
    const res = await dialog.showSaveDialog(mainWindow || undefined, {
      title: opts.title || '保存文件',
      defaultPath: opts.defaultPath || 'export.tsv',
      filters: opts.filters || [
        { name: 'TSV 表格 (*.tsv)', extensions: ['tsv'] },
        { name: 'CSV 表格 (*.csv)', extensions: ['csv'] },
        { name: '文本文件 (*.txt)', extensions: ['txt'] },
      ],
    });
    if (res.canceled || !res.filePath) return { ok: false, canceled: true };
    let content = String(opts.content ?? '');
    if (res.filePath.toLowerCase().endsWith('.csv') && !content.startsWith('\uFEFF')) {
      content = '\uFEFF' + content;
    }
    fs.writeFileSync(res.filePath, content, 'utf8');
    return { ok: true, filePath: res.filePath };
  } catch (err) {
    return { ok: false, error: String(err && err.message || err) };
  }
});

app.whenReady().then(async () => {
  const backendReady = await ensureBackendRunning();
  createWindow(backendReady);

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow(backendReady);
  });
});

app.on('before-quit', () => {
  stopOwnedBackend();
});

app.on('window-all-closed', () => {
  stopOwnedBackend();
  if (process.platform !== 'darwin') app.quit();
});
