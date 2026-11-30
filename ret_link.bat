@echo off
cd /d "%~dp0"
title Skift link paa dine offers
chcp 65001 >nul
set "V="
echo.
echo === Skift det gamle link til https://epixkeys.site/s/redeem paa ALLE konti paa dine offers (1 aar og 2 aar) ===
echo === Kun linket aendres - Login, key og resten af teksten bliver som det er ===
echo.
echo   1 = Se kun hvad der ville blive rettet (aendrer intet)
echo   2 = Ret EN konto som test (kig bagefter paa Eldorado)
echo   3 = Ret ALLE konti
echo   4 = Fortryd (saet tilbage fra den nyeste sikkerhedskopi)
echo.
set /p V=Vaelg 1, 2, 3 eller 4 og tryk Enter: 
if "%V%"=="1" py ret_offers.py --link --se
if "%V%"=="2" py ret_offers.py --link --test
if "%V%"=="3" py ret_offers.py --link
if "%V%"=="4" py ret_offers.py --gendan
if not "%V%"=="1" if not "%V%"=="2" if not "%V%"=="3" if not "%V%"=="4" echo Ugyldigt valg - der er ikke aendret noget.
echo.
pause
