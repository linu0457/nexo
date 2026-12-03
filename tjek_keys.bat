@echo off
cd /d "%~dp0"
title Tjek keys og ordrer
chcp 65001 >nul
echo.
echo === Tjekker dine keys og ordrer for dubletter og brugte keys (laeser kun, aendrer ingenting) ===
echo === Til redeem-tjekket: laeg CSV-eksporten fra key-siden i denne mappe (navnet er lige meget) ===
echo.
py tjek_keys.py %*
echo.
pause
