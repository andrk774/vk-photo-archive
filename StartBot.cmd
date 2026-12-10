@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  call Setup.cmd
  if errorlevel 1 goto end
)
".venv\Scripts\python.exe" -c "import requests, dotenv" >nul 2>nul
if errorlevel 1 (
  call Setup.cmd
  if errorlevel 1 goto end
)
".venv\Scripts\python.exe" local_settings.py
if errorlevel 1 (
  echo Configure both VK tokens and the community ID in the browser.
  echo Save settings, stop this window with Ctrl+C, then run StartBot.cmd again.
  ".venv\Scripts\python.exe" geo_web.py --settings
  goto end
)
".venv\Scripts\python.exe" bot.py
:end
pause
