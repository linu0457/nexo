@echo off
cd /d "%~dp0"
title Tjek keys og ordrer
chcp 65001 >nul
echo.
echo === Tjekker dine keys og ordrer for dubletter og brugte keys (laeser kun, aendrer ingenting) ===
echo === Til redeem-tjekket: gem eksporten fra key-siden som keys_status.csv i denne mappe ===
echo.
py tjek_keys.py %*
echo.
pause
