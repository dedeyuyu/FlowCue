@echo off
chcp 65001 >nul
cd /d "%~dp0v3_frontend"
if not exist "dist\index.html" (
  echo [FlowCue v3.0] Building frontend bundle...
  call npm run build
)
echo [FlowCue v3.0] Launching FlowCue v3.0 Desktop (Electron GPU-Accelerated)...
if exist "node_modules\electron\dist\electron.exe" (
  start "" "node_modules\electron\dist\electron.exe" .
) else (
  start "" npx electron .
)
