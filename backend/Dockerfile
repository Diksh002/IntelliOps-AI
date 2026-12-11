# ==============================================================================
# IntelliOps AI — Production Backend Dockerfile (FastAPI)
# ==============================================================================
# Supported runtime: Python 3.12 (consistent with documentation & test suites)
FROM python:3.12-slim

# Prevent Python from writing .pyc files and force unbuffered output
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    HOST=0.0.0.0 \
    PORT=8000 \
    DATABASE_PATH=/app/data/datascout.db \
    REPORTS_DIR=/app/data/reports

WORKDIR /app

# Install minimal OS dependencies needed for native extensions & health checks, and apply OS security patches
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    curl \
    zlib1g \
    && rm -rf /var/lib/apt/lists/*

# Create dedicated non-root user and persistent data directories
RUN groupadd -g 10001 appuser && \
    useradd -u 10001 -g appuser -m -s /bin/sh appuser && \
    mkdir -p /app/data /app/data/reports && \
    chown -R appuser:appuser /app

# Layer cache: install dependencies first
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade "pip>=26.2.0" "setuptools>=78.1.1" && \
    pip install --no-cache-dir -r requirements.txt

# Copy application source code
COPY . .

# Ensure permissions for entrypoint and non-root user
RUN chmod +x /app/docker-entrypoint.sh && \
    chown -R appuser:appuser /app

# Switch to non-root user
USER appuser

# Expose internal ASGI port (accessible on container network only, not host)
EXPOSE 8000

# Health check against dedicated endpoint
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).getcode() == 200 else 1)"

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["python", "main.py", "--prod"]
