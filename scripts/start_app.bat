@echo off
chcp 65001 >nul
cd /d "%~dp0.."
REM Frontend + backend only. This script does NOT probe, launch, or wait for
REM ComfyUI. Use scripts\start.bat when you want the whole stack (it launches
REM ComfyUI too). Generation needs ComfyUI already running on GACHA_COMFY_URL;
REM if it is down the UI still works, only image generation fails.
REM A named visible console is the user's handle: Ctrl+C or the X button stops
REM the server. Never hide this window.
title GachaForge App (no ComfyUI) - Ctrl+C or close window to stop
setlocal EnableDelayedExpansion

echo ============================================================
echo   GachaForge / app only (ComfyUI is NOT managed here)
echo ============================================================
echo.

if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo [app] .env created from .env.example
)

REM Same interpreter probe as start.bat. Runtime lives in the project now.
REM Never look into WorkBuddy; never auto-download. GACHA_PYTHON is the escape hatch.
set "PY="
set "CORECHECK=import fastapi,uvicorn,sqlalchemy,alembic,httpx,websockets,PIL"

if defined GACHA_PYTHON (
  "%GACHA_PYTHON%" -c "%CORECHECK%" >nul 2>&1
  if not errorlevel 1 set "PY=%GACHA_PYTHON%"
)
if not defined PY if exist "runtime\python\python.exe" (
  "runtime\python\python.exe" -c "%CORECHECK%" >nul 2>&1
  if not errorlevel 1 set "PY=runtime\python\python.exe"
)
if not defined PY if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "%CORECHECK%" >nul 2>&1
  if not errorlevel 1 set "PY=.venv\Scripts\python.exe"
)
if not defined PY (
  python -c "%CORECHECK%" >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo [app] FAILED: no Python with the core dependencies was found.
  echo [app] Checked GACHA_PYTHON, project runtime\python, .venv and PATH.
  echo [app] Fix: python scripts\localize_runtime.py
  goto :fail
)
echo [app] Python: %PY%

REM Local ONNX deps: project runtime ships them; vendor/pydeps is the fallback.
REM Replace PYTHONPATH, not append: a WorkBuddy terminal injects a shim.
set "PYDEPS=%CD%\vendor\pydeps"
if not exist "%PYDEPS%\onnxruntime" (
  echo [app] Vendoring local ONNX deps - no download
  "%PY%" scripts\vendor_deps.py --if-missing
)
if exist "%PYDEPS%\onnxruntime" set "PYTHONPATH=%PYDEPS%"

REM ---- App-only: no link_unet_models, no probe_comfy, no ComfyUI autostart --
REM ComfyUI is left completely alone here. If you also want generation, open
REM ComfyUI yourself (or use start.bat). The backend auto-detects it on demand.

"%PY%" scripts\init_db.py || goto :fail
"%PY%" scripts\migrate_legacy.py --if-empty || goto :fail

REM ---- Free the port first: one double-click = one fresh server -------------
REM probe_server --kill only touches our own run_server.py/uvicorn process.
"%PY%" scripts\probe_server.py --kill
if errorlevel 1 goto :fail

echo [app] Starting app - browser opens automatically...
"%PY%" scripts\run_server.py || goto :fail
goto :eof

:fail
echo [app] FAILED. See the error above.
if not "%GACHA_NO_PAUSE%"=="1" pause
goto :eof
