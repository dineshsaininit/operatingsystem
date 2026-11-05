@echo off
cd /d "%~dp0"
echo.
echo Task Assigner is starting for everyone on this network.
echo Share one of these addresses with your team, followed by :8000
ipconfig | findstr /c:"IPv4"
echo.
echo Example: http://192.168.1.20:8000
echo Use this on a trusted network only. Traffic here is not encrypted.
echo.
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
