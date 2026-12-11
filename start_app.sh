#!/usr/bin/env bash
# ==============================================================================
# IntelliOps AI — Local Development Startup Script (POSIX)
# ==============================================================================
set -e

echo "===================================================================="
echo "Starting IntelliOps AI Platform (Local Development Mode)"
echo "===================================================================="
echo "NOTICE: Starting development servers on loopback (127.0.0.1)."
echo "In production, the backend must run behind an authenticated ingress proxy."
echo ""

# Start backend on 127.0.0.1
(cd backend && export APP_ENV=development && export HOST=127.0.0.1 && python main.py --reload) &
BACKEND_PID=$!

# Start frontend
(cd frontend && npm run dev) &
FRONTEND_PID=$!

echo "Backend running at:  http://127.0.0.1:8000"
echo "Frontend running at: http://localhost:3000"
echo "Swagger UI at:       http://127.0.0.1:8000/docs"
echo ""

trap "kill $BACKEND_PID $FRONTEND_PID 2>/dev/null || true" EXIT INT TERM
wait
