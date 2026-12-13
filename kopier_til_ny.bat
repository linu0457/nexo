@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Kopier offers fra gammel til ny Eldorado-konto
echo.
echo  === Kopier offers fra den GAMLE Eldorado-konto til den NYE (kun offeret, ikke kontiene) ===
echo.
echo  Hvert nyt offer faar 1 key fra keys.txt og bliver sat paa PAUSE. Den gamle konto bliver kun laest.
echo  Du skal bruge den gamle kontos noegler i .env som GAMMEL_ELDORADO_CLIENT_ID og GAMMEL_ELDORADO_CLIENT_SECRET.
echo.
py kopier_til_ny.py %*
if errorlevel 3 (
  echo.
  echo  Der mangler noegler til den gamle konto i .env. Notesblok aabnes nu.
  echo  Skriv de to linjer GAMMEL_... med den gamle kontos noegler, gem og luk Notesblok.
  pause
  start /wait notepad "%~dp0.env"
  echo.
  py kopier_til_ny.py %*
)
echo.
pause
