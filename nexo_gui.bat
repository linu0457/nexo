@echo off
cd /d "%~dp0"
chcp 65001 >nul
py -c "import tkinter" >nul 2>&1
if errorlevel 1 goto mangler
where pyw >nul 2>&1
if errorlevel 1 goto mangler
start "" pyw nexo_gui.py %*
exit /b 0
:mangler
echo.
echo  Kunne ikke starte vinduet: Python mangler tkinter (eller pyw).
echo  Installer Python igen fra python.org og saet kryds ved "tcl/tk and IDLE". Indtil da kan du bruge opdater_konsol.bat.
echo.
pause
