@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  call Setup.cmd
  if errorlevel 1 goto end
)
".venv\Scripts\python.exe" -c "import requests, dotenv, yt_dlp, imageio_ffmpeg" >nul 2>nul
if errorlevel 1 (
  call Setup.cmd
  if errorlevel 1 goto end
)
if not exist ".env" copy ".env.example" ".env" >nul
".venv\Scripts\python.exe" geo_web.py %*
:end
pause
