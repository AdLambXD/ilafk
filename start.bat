@echo off
rem Double-click to start. All arguments are passed to `ilafk`.
chcp 65001 >nul
cd /d "%~dp0"
title ilafk - AFK (F6 upgrade / F10 hud / Ctrl+Alt+Q quit)

set "UV=uv"
if exist "%LOCALAPPDATA%\Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe" (
    set "UV=%LOCALAPPDATA%\Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"
)

"%UV%" run ilafk %*
echo.
echo exit code: %ERRORLEVEL%
pause
