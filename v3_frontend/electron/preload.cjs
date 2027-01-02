/* eslint-disable @typescript-eslint/no-var-requires */
const { contextBridge, ipcRenderer, webUtils } = require('electron');

contextBridge.exposeInMainWorld('flowcueNative', {
  isElectron: true,
  getBackendUrl: () => ipcRenderer.invoke('flowcue:get-backend-url'),
  getCoreToken: () => ipcRenderer.invoke('flowcue:get-core-token'),
  pickFolder: (opts) => ipcRenderer.invoke('flowcue:pick-folder', opts || {}),
  pickFiles: (opts) => ipcRenderer.invoke('flowcue:pick-files', opts || {}),
  revealPath: (targetPath) => ipcRenderer.invoke('flowcue:reveal-path', targetPath),
  setZoomFactor: (factor) => ipcRenderer.invoke('flowcue:set-zoom-factor', factor),
  openExternal: (url) => ipcRenderer.invoke('flowcue:open-external', url),
  getWindowHwnd: () => ipcRenderer.invoke('flowcue:get-window-hwnd'),
  getWindowScale: () => ipcRenderer.invoke('flowcue:get-window-scale'),
  saveTextFile: (opts) => ipcRenderer.invoke('flowcue:save-text-file', opts || {}),
  getPathForFile: (file) => {
    try {
      if (webUtils && typeof webUtils.getPathForFile === 'function') {
        return webUtils.getPathForFile(file) || '';
      }
      return (file && file.path) || '';
    } catch {
      return (file && file.path) || '';
    }
  },
});
