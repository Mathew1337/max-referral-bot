@echo off
chcp 65001 >nul
cd /d "%~dp0"
docker compose up -d --wait
if errorlevel 1 (
  echo Запустите Docker Desktop, дождитесь готовности и откройте этот файл ещё раз.
  pause
  exit /b 1
)
powershell -NoProfile -File "%~dp0Open-Referral.ps1"
if errorlevel 1 start "" "http://127.0.0.1:8182/login"
