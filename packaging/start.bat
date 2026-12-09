@echo off
rem Double-click to start the AFK helper (F6 upgrade / F10 hud / Ctrl+Alt+Q quit).
chcp 65001 >nul
cd /d "%~dp0"
title ilafk - AFK (F6 upgrade / F10 hud / Ctrl+Alt+Q quit)
echo Starting ilafk...
ilafk.exe %*
echo.
echo exit code: %ERRORLEVEL%
pause
