@echo off
cd /d "%~dp0"
title Tjek Eldorado API
chcp 65001 >nul
echo.
echo === Tjekker alle kald til Eldorado (laeser kun, aendrer ingenting) ===
echo.
py tjek_api.py
echo.
pause
