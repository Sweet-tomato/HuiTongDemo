@echo off
chcp 65001 >nul
setlocal
title 慧瞳净界 demo
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
echo.
echo 服务已退出（错误信息见上方）。
pause
