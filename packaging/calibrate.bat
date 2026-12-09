@echo off
rem Double-click: open the calibration center (F5 capture / F2 mode / Ctrl+S save).
chcp 65001 >nul
cd /d "%~dp0"
title ilafk - Calibration (F5 capture / F2 mode)
echo Opening calibration center...
ilafk.exe calibrate
echo.
echo exit code: %ERRORLEVEL%
pause
