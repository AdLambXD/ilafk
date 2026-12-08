@echo off
rem Double-click: open the calibration center.
rem F5 = capture frame   F2 = overlay/screenshot mode   Ctrl+S = save
chcp 65001 >nul
cd /d "%~dp0"
title ilafk - Calibration (F5 capture / F2 mode)

set "UV=uv"
if exist "%LOCALAPPDATA%\Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe" (
    set "UV=%LOCALAPPDATA%\Microsoft\WinGet\Packages\astral-sh.uv_Microsoft.Winget.Source_8wekyb3d8bbwe\uv.exe"
)

echo Opening calibration center... (F5 capture / F2 mode / Ctrl+S save)
"%UV%" run ilafk calibrate
echo.
echo exit code: %ERRORLEVEL%
pause
