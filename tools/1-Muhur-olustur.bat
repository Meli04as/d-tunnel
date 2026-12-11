@echo off
chcp 65001 >nul
cd /d "%~dp0.."
".venv\Scripts\python.exe" -X utf8 -I tools\surum_muhurle.py olustur
pause
