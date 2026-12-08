@echo off
setlocal
title codeknow - start
cd /d "%~dp0"

rem ---- settings ------------------------------------------------------------
set "PY=python"
set "CLOUDFLARED=%USERPROFILE%\tools\cloudflared.exe"
rem Team server data (knowledge.db + server_secret). Keep the secret: it is part of the link.
set "CODEKNOW_HOME=%LOCALAPPDATA%\Temp\claude\s\515104905437\scratchpad\live\server"
set "TEAM_PORT=8766"
set "SHARE_PORT=8767"
set "SHARE_DIR=%~dp0codeknow-share"
set "PLUGIN_DIR=%~dp0codeknow-plugin"
rem Fixed link (Cloudflare named tunnel). Leave PUBLIC_URL empty to use a random quick-tunnel link instead.
set "PUBLIC_URL="
set "TUNNEL_NAME=codeknow"
set "LOGDIR=%TEMP%\codeknow-logs"
set "LOG=%LOGDIR%\tunnel.log"
rem --------------------------------------------------------------------------

if not exist "%CLOUDFLARED%" ( echo cloudflared not found at %CLOUDFLARED% & goto :fail )
if not exist "%CODEKNOW_HOME%\server_secret" ( echo No server_secret in %CODEKNOW_HOME% & goto :fail )
%PY% -c "import codeknow" 2>nul || ( echo codeknow is not installed for %PY% & goto :fail )

if not exist "%LOGDIR%" mkdir "%LOGDIR%"
echo [1/5] Stopping old codeknow servers and tunnels...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'codeknow\.teamserver|serve_share\.py|cloudflared.*127\.0\.0\.1:(%TEAM_PORT%|%SHARE_PORT%)' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo [2/5] Checking Ollama (embeddings)...
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:11434/api/tags | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  where ollama >nul 2>nul && ( start "ollama" /min ollama serve & echo        started ollama ) || echo        WARNING: Ollama not running - search falls back to names only
)

echo [3/5] Starting team server on port %TEAM_PORT%...
start "codeknow team server" /min cmd /c "%PY% -m codeknow.teamserver --host 127.0.0.1 --port %TEAM_PORT% > "%LOGDIR%\teamserver.log" 2>&1"

echo [4/5] Starting share server on port %SHARE_PORT%...
start "codeknow share server" /min cmd /c "%PY% -u "%PLUGIN_DIR%\tools\serve_share.py" "%SHARE_DIR%" %SHARE_PORT% %TEAM_PORT% > "%LOGDIR%\share.log" 2>&1"

echo [5/5] Starting Cloudflare tunnel (takes ~10 seconds)...
if exist "%LOG%" del "%LOG%"
if defined PUBLIC_URL (
  start "codeknow tunnel" /min cmd /c ""%CLOUDFLARED%" tunnel --no-autoupdate run --url http://127.0.0.1:%SHARE_PORT% %TUNNEL_NAME% > "%LOG%" 2>&1"
  %PY% "%PLUGIN_DIR%\tools\publish_link.py" "%PUBLIC_URL%" "%CODEKNOW_HOME%" || goto :fail
) else (
  start "codeknow tunnel" /min cmd /c ""%CLOUDFLARED%" tunnel --no-autoupdate --url http://127.0.0.1:%SHARE_PORT% > "%LOG%" 2>&1"
  %PY% "%PLUGIN_DIR%\tools\publish_link.py" "%LOG%" "%CODEKNOW_HOME%" || goto :fail
)
echo Logs: %LOGDIR%
pause
exit /b 0

:fail
echo.
echo start.bat failed - see the message above.
pause
exit /b 1
