@echo off
cd /d "%~dp0"
echo Starting ytmetaconverter on http://127.0.0.1:5050 ...
start "" http://127.0.0.1:5050
".venv\Scripts\python.exe" app.py
pause
