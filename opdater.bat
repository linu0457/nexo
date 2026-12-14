@echo off
cd /d "%~dp0"
rem Aabner Nexo-vinduet og opdaterer i det. Uden tkinter bruges det gamle konsol-vindue (opdater_konsol.bat).
py -c "import tkinter" >nul 2>&1
if errorlevel 1 goto konsol
where pyw >nul 2>&1
if errorlevel 1 goto konsol
start "" pyw nexo_gui.py --opdater
exit /b 0
:konsol
call opdater_konsol.bat
