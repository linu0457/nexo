@echo off
cd /d "%~dp0"
title Ret konti paa dine offers
chcp 65001 >nul
set "V="
echo.
echo === Ret de konti der ALLEREDE ligger oppe (key i Login + ny Additional info) ===
echo.
echo   1 = Se kun hvad der ville blive rettet (aendrer intet)
echo   2 = Ret EN konto som test (kig bagefter paa Eldorado)
echo   3 = Ret ALLE konti
echo   4 = Fortryd (saet tilbage fra den nyeste sikkerhedskopi)
echo.
set /p V=Vaelg 1, 2, 3 eller 4 og tryk Enter: 
if "%V%"=="1" py ret_offers.py --se
if "%V%"=="2" py ret_offers.py --test
if "%V%"=="3" py ret_offers.py
if "%V%"=="4" py ret_offers.py --gendan
if not "%V%"=="1" if not "%V%"=="2" if not "%V%"=="3" if not "%V%"=="4" echo Ugyldigt valg - der er ikke aendret noget.
echo.
pause
