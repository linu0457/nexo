@echo off
cd /d "%~dp0"
title Ret Additional info
chcp 65001 >nul
echo.
echo === Retter anmeldelses-linjen i Additional info-teksterne ===
py ret_tekst.py %*
echo.
pause
