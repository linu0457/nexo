@echo off
cd /d "%~dp0"
title Tjek Eldorados API-liste
chcp 65001 >nul
echo.
echo === Henter Eldorados liste over kald (laeser kun, aendrer ingenting) ===
echo.
py tjek_endpoints.py
echo.
pause
