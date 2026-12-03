@echo off
cd /d %~dp0
where pythonw >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Please ask your Muse to set it up.
  pause
  exit /b
)
if exist avatar_vt\rig.json (
  start "" pythonw vt_app.py
) else (
  start "" pythonw avatar_app.py
)
