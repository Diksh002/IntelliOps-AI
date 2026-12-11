@echo off
echo ====================================================================
echo Starting IntelliOps AI Platform (Local Development Mode)
echo ====================================================================
echo NOTICE: Starting development servers on loopback (127.0.0.1).
echo In production, the backend must run behind an authenticated ingress proxy.
echo.

start "IntelliOps Backend (Dev)" cmd /k "cd backend && set APP_ENV=development && set HOST=127.0.0.1 && venv\Scripts\python main.py --reload"
start "IntelliOps Frontend (Dev)" cmd /k "cd frontend && npm run dev"

echo Backend running at:  http://127.0.0.1:8000
echo Frontend running at: http://localhost:3000
echo Swagger UI at:       http://127.0.0.1:8000/docs
echo.
pause
