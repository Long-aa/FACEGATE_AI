@echo off
chcp 65001 > nul
title FaceGate AI - Khoi dong he thong

set "BACKEND_PY=python"
if exist "%~dp0backend\.venv\Scripts\python.exe" set "BACKEND_PY=%~dp0backend\.venv\Scripts\python.exe"

set "AI_PY=python"
if exist "%~dp0ai-service\.venv\Scripts\python.exe" set "AI_PY=%~dp0ai-service\.venv\Scripts\python.exe"

echo ===================================================
echo       HE THONG KIEM SOAT RA VAO FACEGATE AI
echo ===================================================
echo.
echo [1/4] Dang khoi dong Backend API (Port 8000)...
start "FaceGate - Backend API" cmd /k "cd /d %~dp0backend && "%BACKEND_PY%" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload"

echo [2/4] Dang khoi dong AI Service (Port 8001)...
start "FaceGate - AI Service" cmd /k "cd /d %~dp0ai-service && "%AI_PY%" -m uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload"

echo [3/4] Dang khoi dong Device Service (Port 8002)...
start "FaceGate - Device Service" cmd /k "cd /d %~dp0device-service && "%BACKEND_PY%" -m uvicorn app.main:app --host 0.0.0.0 --port 8002 --reload"

echo [4/4] Dang khoi dong Frontend Next.js (Port 3000)...
start "FaceGate - Frontend" cmd /k "cd /d %~dp0frontend && npm run dev"

echo.
echo ===================================================
echo Tat ca cac dich vu da duoc khoi dong trong cac cua so rieng!
echo.
echo - Frontend:       http://localhost:3000
echo - Backend:        http://localhost:8000
echo - Swagger:        http://localhost:8000/docs
echo - AI Micro:       http://localhost:8001
echo - Device Service: http://localhost:8002
echo.
echo Tai khoan dang nhap: admin@facegate.ai / Admin@123
echo ===================================================
timeout /t 3 > nul 2>&1 || ping 127.0.0.1 -n 3 > nul
