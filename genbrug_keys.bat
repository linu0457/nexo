@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Laeg keys tilbage i koeen
echo.
echo  === Laeg keys tilbage i koeen (ogsaa keys der staar i keys_used.txt) ===
echo.
echo  Notesblok aabnes nu. Indsaet keysene (en pr. linje), gem og luk Notesblok.
echo  Programmet tjekker bagefter at de ikke allerede ligger oppe, i koeen eller er brugt, og spoerger foer noget aendres.
echo.
pause
type nul > keys_genbrug.txt
start /wait notepad "%~dp0keys_genbrug.txt"
echo.
py genbrug_keys.py %*
echo.
pause
