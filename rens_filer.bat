@echo off
cd /d "%~dp0"
rem Everything is on ONE line below on purpose: the cleaner may put a clean copy of this file back while it runs, and cmd must not read more of it afterwards.
py rens_filer.py %* & echo. & pause & exit /b
