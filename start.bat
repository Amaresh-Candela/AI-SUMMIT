@echo off
setlocal
title codeknow - start
cd /d "%~dp0"

if /i "%~1"=="--public" set "CODEKNOW_PUBLIC=1"
if /i "%~1"=="--help" goto :usage
if not "%~1"=="" if /i not "%~1"=="--public" goto :usage

if not defined CODEKNOW_HOME set "CODEKNOW_HOME=%LOCALAPPDATA%\codeknow\server"
set "CODEKNOW_TUNNEL_NAME=%TUNNEL_NAME%"
if not defined CODEKNOW_TUNNEL_NAME set "CODEKNOW_TUNNEL_NAME=codeknow"
set "TUNNEL_NAME="
set "TEAM_PORT=8766"
set "SHARE_PORT=8767"
set "STATE=%~dp0.codeknow-setup"
set "SHARE_DIR=%~dp0codeknow-share"
set "PLUGIN_DIR=%~dp0codeknow-plugin"
set "LOGDIR=%STATE%\logs"
set "LOG=%LOGDIR%\tunnel.log"
set "PY=%STATE%\venv\Scripts\python.exe"

where git >nul 2>nul || (echo Git for Windows is required. & goto :fail)
if defined CODEKNOW_PUBLIC if not defined CLOUDFLARED call :find_cloudflared
if defined CODEKNOW_PUBLIC if not exist "%CLOUDFLARED%" (
  echo cloudflared was not found. Install it or set CLOUDFLARED to its executable path.
  goto :fail
)

powershell -NoProfile -Command "$listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners(); if ($listeners.Port -contains %TEAM_PORT% -or $listeners.Port -contains %SHARE_PORT%) { exit 1 }"
if errorlevel 1 (
  echo Ports %TEAM_PORT% and %SHARE_PORT% must be free. Close any previous Codeknow server windows.
  goto :fail
)

if not exist "%PY%" (
  python -c "import sys; sys.exit(not sys.version_info >= (3, 10))" >nul 2>nul
  if errorlevel 1 (
    py -3 -c "import sys; sys.exit(not sys.version_info >= (3, 10))" >nul 2>nul
    if errorlevel 1 (
      echo Python 3.10 or newer is required. Install it and run start.bat again.
      goto :fail
    )
    py -3 -m venv "%STATE%\venv" || goto :fail
  ) else (
    python -m venv "%STATE%\venv" || goto :fail
  )
)

echo Building and installing Codeknow...
if not exist "%LOGDIR%" mkdir "%LOGDIR%" || goto :fail
if not exist "%SHARE_DIR%" mkdir "%SHARE_DIR%" || goto :fail
"%PY%" -m pip install "%~dp0codeknow" || goto :fail
"%PY%" -m pip wheel --no-deps --wheel-dir "%SHARE_DIR%" "%~dp0codeknow" || goto :fail

echo Checking Ollama...
powershell -NoProfile -Command "$url = & $env:PY -c 'from codeknow.config import ollama_url; print(ollama_url())'; try { Invoke-RestMethod -TimeoutSec 3 ($url + '/api/tags') | Out-Null } catch { $ollama = Get-Command ollama -ErrorAction SilentlyContinue; if (([uri]$url).IsLoopback -and $ollama) { Start-Process -FilePath $ollama.Source -ArgumentList 'serve' -WindowStyle Hidden } else { Write-Host 'Ollama is unavailable. Codeknow will start without embeddings.' } }"

echo Starting Codeknow servers...
start "codeknow team server" /min "%ComSpec%" /d /s /c ""%PY%" -m codeknow.teamserver --host 127.0.0.1 --port %TEAM_PORT% > "%LOGDIR%\teamserver.log" 2>&1"
start "codeknow share server" /min "%ComSpec%" /d /s /c ""%PY%" -u "%PLUGIN_DIR%\tools\serve_share.py" "%SHARE_DIR%" %SHARE_PORT% %TEAM_PORT% > "%LOGDIR%\share.log" 2>&1"
powershell -NoProfile -Command "foreach ($port in %TEAM_PORT%,%SHARE_PORT%) { for ($i = 0; $i -lt 20; $i++) { try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 ('http://127.0.0.1:' + $port + '/') | Out-Null; break } catch { if ($i -eq 19) { exit 1 }; Start-Sleep -Milliseconds 500 } } }"
if errorlevel 1 goto :fail

set "LINK=http://127.0.0.1:%SHARE_PORT%"
if not defined CODEKNOW_PUBLIC goto :publish
if defined PUBLIC_URL goto :named_tunnel
set "LINK=%LOG%"
type nul > "%LOG%"
start "codeknow tunnel" /min "%ComSpec%" /d /s /c ""%CLOUDFLARED%" tunnel --no-autoupdate --url http://127.0.0.1:%SHARE_PORT% > "%LOG%" 2>&1"
goto :publish

:named_tunnel
set "LINK=%PUBLIC_URL%"
start "codeknow tunnel" /min "%ComSpec%" /d /s /c ""%CLOUDFLARED%" tunnel --no-autoupdate run --url http://127.0.0.1:%SHARE_PORT% "%CODEKNOW_TUNNEL_NAME%" > "%LOG%" 2>&1"

:publish
"%PY%" "%PLUGIN_DIR%\tools\publish_link.py" "%LINK%" "%STATE%" "%SHARE_DIR%" || goto :fail
echo Logs are in "%LOGDIR%".
exit /b 0

:usage
echo Usage: start.bat [--public]
echo Set PUBLIC_URL and optionally TUNNEL_NAME to use a configured named tunnel.
echo Set CODEKNOW_OLLAMA_URL to use a specific Ollama endpoint.
exit /b 0

:find_cloudflared
for %%F in ("%USERPROFILE%\tools\cloudflared.exe" "%ProgramFiles(x86)%\cloudflared\cloudflared.exe" "%ProgramFiles%\cloudflared\cloudflared.exe") do if not defined CLOUDFLARED if exist "%%~F" set "CLOUDFLARED=%%~F"
if not defined CLOUDFLARED for /f "delims=" %%F in ('where cloudflared.exe 2^>nul') do if not defined CLOUDFLARED set "CLOUDFLARED=%%F"
exit /b 0

:fail
echo Setup failed. Server logs, if created, are in "%LOGDIR%".
exit /b 1
