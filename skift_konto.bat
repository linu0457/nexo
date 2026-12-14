@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Skift Eldorado-konto
echo.
echo  === Skift til en anden Eldorado-konto ===
echo.
echo  1. Programmerne stoppes.
echo  2. ALT fra den gamle konto gemmes i mappen "arkiv" ^(zip + laesbar JSON + Excel-fil^).
echo  3. Siden nulstilles, saa den starter frisk. Intet bliver slettet - det flyttes til arkivet.
echo  4. .env aabnes, saa du kan saette den nye kontos noegler ind. De skrives aldrig i chatten.
echo.
echo  Tryk Stop i Nexo-vinduet (eller luk de vinduer der koerer start_all.py), hvis du har dem aabne.
echo.
pause
echo.
echo  Stopper opgaven NexoShop ^(hvis den findes^) ...
schtasks /end /tn "NexoShop" >nul 2>&1
timeout /t 6 /nobreak >nul
echo.
py skift_konto.py
if errorlevel 1 (
  echo.
  echo  Der blev IKKE nulstillet noget. Laes beskeden ovenfor.
  echo.
  pause
  exit /b 1
)
echo.
echo  Naeste skridt: .env aabnes nu i Notesblok.
echo  Skift ELDORADO_CLIENT_ID og ELDORADO_CLIENT_SECRET til den NYE kontos noegler.
echo  ^(Er det en anden butik: ret ogsaa SHOP_NAME og Discord-webhooks.^)
echo  Gem filen og luk Notesblok bagefter.
echo.
pause
start /wait notepad "%~dp0.env"
echo.
py skift_konto.py --tjek
echo.
echo  Naar tjekket siger OK: dobbeltklik paa opdater.bat for at starte alt igen.
echo.
pause
