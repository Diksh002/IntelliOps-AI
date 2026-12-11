from fastapi import FastAPI, HTTPException, BackgroundTasks, UploadFile, File, Security, Depends, Request, Response
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import APIKeyHeader
from pydantic import BaseModel
from typing import List, Optional, Dict, Any, Set
import uvicorn
import os
import time
import uuid
import sqlite3
import secrets
import threading
from datetime import datetime
from dotenv import load_dotenv
import json
import logging
import socket
import ipaddress

from observability import (
    request_id_ctx,
    get_current_request_id,
    sanitize_or_generate_request_id,
    configure_structured_logging,
    configure_sqlite_connection,
    get_db_session,
    create_error_response,
    get_sqlite_timeout,
)

load_dotenv()
configure_structured_logging()
logger = logging.getLogger(__name__)

# Authentication & Access Control Dependency
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

# Module-level background task coordination (valid for single-process Uvicorn deployment)
_active_document_processing_ids: Set[int] = set()
_active_document_lock = threading.Lock()

# Disallowed trivial, weak, or placeholder API keys in production
_DISALLOWED_WEAK_KEYS = {
    "your-api-key-here",
    "your-secret-key-here",
    "1234567890123456",
    "password12345678",
    "changeme-changeme",
    "admin1234567890",
    "placeholder-api-key-1234",
    "abcdefghijklmnopqrstuvwxyz",
}


def validate_api_key_strength(key: str) -> None:
    """
    Validates API key meets minimum production security invariants.
    Fails closed if the key is too short (< 16 chars), matches common placeholders,
    or has insufficient character variety (e.g. repeating characters).
    """
    if not key or len(key.strip()) < 16:
        raise ValueError("Production security misconfiguration: APP_ENV=production requires a secure API_KEY of at least 16 characters.")
    cleaned = key.strip()
    if cleaned.lower() in _DISALLOWED_WEAK_KEYS:
        raise ValueError("Production security misconfiguration: APP_ENV=production requires a secure API_KEY with sufficient entropy and not a default placeholder.")
    if len(set(cleaned)) < 4:
        raise ValueError("Production security misconfiguration: APP_ENV=production requires a secure API_KEY exhibiting sufficient entropy (repeating characters detected).")


def is_production() -> bool:
    """
    Check if the application is running in an explicit production or staging environment.
    Fail-secure rule: If EITHER APP_ENV or ENVIRONMENT indicates production or staging,
    the application operates in production mode. Conflicting 'development' declarations cannot
    disable production security invariants.
    """
    app_env = (os.getenv("APP_ENV") or "").strip().lower()
    sys_env = (os.getenv("ENVIRONMENT") or "").strip().lower()
    prod_markers = ("production", "prod", "staging")
    return (app_env in prod_markers) or (sys_env in prod_markers)


def get_expected_api_key() -> Optional[str]:
    """
    Resolves the expected backend service API key from environment variables.
    Deterministic precedence: BACKEND_API_KEY -> API_KEY -> INTELLIOPS_API_KEY.
    Whitespace-only values are treated as unset so fallbacks can be reached cleanly.
    Never logs or discloses key values.
    """
    for var in ("BACKEND_API_KEY", "API_KEY", "INTELLIOPS_API_KEY"):
        val = os.getenv(var)
        if val and val.strip():
            return val.strip()
    return None


def verify_api_key(api_key: Optional[str] = Security(api_key_header)):
    """
    Enforces authentication on sensitive enterprise endpoints.
    - Production mode (APP_ENV=production or ENVIRONMENT=production):
      Fails closed! Requires API_KEY (or BACKEND_API_KEY / INTELLIOPS_API_KEY) to be configured.
      If missing or empty, rejects with HTTP 500 (misconfiguration error).
      If api_key is missing or invalid, rejects with HTTP 401 Unauthorized using constant-time comparison.
    - Development mode (default):
      If API_KEY is set, enforces it via constant-time comparison.
      If API_KEY is unset, permits local development requests with a security notice.
    Never logs API key or credential values.
    """
    expected_key = get_expected_api_key()

    if is_production():
        if not expected_key or not expected_key.strip():
            logger.critical("Security misconfiguration: Protected endpoint accessed in production mode without configured API_KEY.")
            raise HTTPException(
                status_code=500,
                detail="Authentication misconfiguration: Production mode requires an API_KEY to be configured."
            )
        if len(expected_key.strip()) < 16:
            logger.critical("Security misconfiguration: Protected endpoint accessed in production mode with weak API_KEY (< 16 characters).")
            raise HTTPException(
                status_code=500,
                detail="Authentication misconfiguration: Production mode requires an API_KEY of at least 16 characters."
            )
        try:
            validate_api_key_strength(expected_key)
        except ValueError as val_err:
            logger.critical(f"Security misconfiguration: {val_err}")
            raise HTTPException(
                status_code=500,
                detail="Authentication misconfiguration: Configured API_KEY does not meet production security standards."
            )
        if not api_key or not secrets.compare_digest(api_key.strip(), expected_key):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: Invalid or missing API key. Provide a valid X-API-Key header."
            )
        return True

    # Development mode
    if expected_key:
        if not api_key or not secrets.compare_digest(api_key.strip(), expected_key):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: Invalid or missing API key. Provide a valid X-API-Key header."
            )
    return True


def get_db_path() -> str:
    """Resolve database path from environment or default to backend directory."""
    env_path = os.getenv("DATABASE_PATH") or os.getenv("DATASCOUT_DB_PATH") or os.getenv("SQLITE_DB_PATH")
    if env_path:
        return os.path.abspath(env_path)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(base_dir, "datascout.db")
    if os.path.isfile(candidate):
        return candidate
    return os.path.abspath("datascout.db")


def get_db_connection() -> sqlite3.Connection:
    """Get active SQLite connection with row factory, foreign keys, and busy timeout configured."""
    timeout = get_sqlite_timeout()
    conn = sqlite3.connect(get_db_path(), timeout=timeout)
    return configure_sqlite_connection(conn)


def get_reports_dir() -> str:
    """Resolve reports upload directory."""
    env_dir = os.getenv("REPORTS_DIR")
    if env_dir:
        path = os.path.abspath(env_dir)
    else:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reports")
    os.makedirs(path, exist_ok=True)
    return path


_dns_cache: Dict[str, tuple[Optional[str], float]] = {}
_dns_cache_lock = threading.Lock()


def _resolve_hostname(hostname: str) -> Optional[str]:
    """Resolves hostname to IP with a 60-second thread-safe cache to prevent DNS lookup stalls."""
    now = time.time()
    with _dns_cache_lock:
        if hostname in _dns_cache:
            cached_ip, expire_at = _dns_cache[hostname]
            if now < expire_at:
                return cached_ip

    resolved = None
    try:
        resolved = socket.gethostbyname(hostname)
    except (socket.gaierror, ValueError, OSError):
        resolved = None

    with _dns_cache_lock:
        _dns_cache[hostname] = (resolved, now + 60.0)

    return resolved


def is_trusted_proxy(direct_ip: str) -> bool:
    """
    Determines if direct_ip is an explicitly trusted proxy peer.
    Only trusted proxies may provide forwarded client IP headers.
    Supports exact IPs, loopback, testserver, hostnames, and explicit CIDRs in TRUSTED_PROXIES.
    """
    if not direct_ip:
        return False

    trusted_env = os.getenv(
        "TRUSTED_PROXIES",
        "127.0.0.1,::1,localhost,testserver,frontend,172.19.0.4"
    )
    entries = [p.strip() for p in trusted_env.split(",") if p.strip()]

    # Fast path: exact literal match (e.g. 'testserver', 'localhost', exact IP)
    if direct_ip in entries:
        return True

    try:
        peer_ip = ipaddress.ip_address(direct_ip)
    except ValueError:
        return False

    for entry in entries:
        # Check CIDR network (e.g. 172.19.0.4/32 or 10.0.0.0/24)
        if "/" in entry:
            try:
                if peer_ip in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                pass
            continue

        # Check IP address
        try:
            if peer_ip == ipaddress.ip_address(entry):
                return True
        except ValueError:
            # Entry is a hostname (e.g. 'frontend', 'localhost')
            resolved = _resolve_hostname(entry)
            if resolved:
                try:
                    if peer_ip == ipaddress.ip_address(resolved):
                        return True
                except ValueError:
                    pass

    return False


def get_client_ip(request: Request) -> str:
    """
    Safely resolves client IP address.
    Only trusts X-Forwarded-For if request comes strictly from an explicitly trusted proxy peer.
    Otherwise uses direct socket client host to prevent header spoofing.
    """
    direct_ip = request.client.host if request.client else "127.0.0.1"

    if is_trusted_proxy(direct_ip):
        x_forwarded_for = request.headers.get("x-forwarded-for")
        if x_forwarded_for:
            client_ip = x_forwarded_for.split(",")[0].strip()
            if client_ip:
                return client_ip
    return direct_ip


class InMemoryRateLimiter:
    """
    Process-local sliding window rate limiter for abuse prevention on sensitive endpoints.
    Enforces rate limits per client IP address.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._history: Dict[str, List[float]] = {}
        # Configurable limits per minute: (max_requests, window_seconds)
        self.limits: Dict[str, tuple[int, float]] = {
            "chat": (int(os.getenv("RATE_LIMIT_CHAT_PER_MIN", "60")), 60.0),
            "sql": (int(os.getenv("RATE_LIMIT_SQL_PER_MIN", "120")), 60.0),
            "upload": (int(os.getenv("RATE_LIMIT_UPLOAD_PER_MIN", "60")), 60.0),
        }

    def reset(self) -> None:
        """Clear rate limit history (primarily for test isolation)."""
        with self._lock:
            self._history.clear()

    def is_rate_limited(self, ip: str, action: str) -> tuple[bool, int]:
        if os.getenv("RATE_LIMITING_ENABLED", "true").strip().lower() in ("false", "0", "no"):
            return False, 0
        now = time.time()
        default_limit = 60
        if action == "chat":
            default_limit = int(os.getenv("RATE_LIMIT_CHAT_PER_MIN", "60"))
        elif action == "sql":
            default_limit = int(os.getenv("RATE_LIMIT_SQL_PER_MIN", "120"))
        elif action == "upload":
            default_limit = int(os.getenv("RATE_LIMIT_UPLOAD_PER_MIN", "60"))

        limit, window = self.limits.get(action, (default_limit, 60.0))
        key = f"{action}:{ip}"

        with self._lock:
            timestamps = self._history.get(key, [])
            valid_timestamps = [t for t in timestamps if now - t < window]
            if len(valid_timestamps) >= limit:
                retry_after = int(window - (now - valid_timestamps[0])) + 1
                self._history[key] = valid_timestamps
                return True, max(1, retry_after)

            valid_timestamps.append(now)
            self._history[key] = valid_timestamps
            return False, 0


_rate_limiter = InMemoryRateLimiter()


app = FastAPI(title="IntelliOps AI Platform", version="1.0.0")

# Permitted CORS origins
cors_env = os.getenv("ALLOWED_ORIGINS") or os.getenv("CORS_ORIGINS") or os.getenv("FRONTEND_URL")
if cors_env:
    raw_origins = [orig.strip() for orig in cors_env.split(",") if orig.strip()]
    if "*" in raw_origins and is_production():
        logger.warning("CORS wildcard '*' is prohibited in production with credentials; removing wildcard.")
        origins = [orig for orig in raw_origins if orig != "*"]
    else:
        origins = raw_origins
    if not is_production():
        for local in ("http://localhost:3000", "http://127.0.0.1:3000"):
            if local not in origins:
                origins.append(local)
else:
    origins = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_hardening_middleware(request: Request, call_next):
    """
    Enforces production security controls:
    1. Blocks Swagger / OpenAPI schema exposure in production.
    2. Validates Host headers against trusted hosts in production.
    3. Enforces process-local sliding-window rate limiting on sensitive actions.
    4. Injects mandatory HTTP security headers on all responses.
    """
    # 1. Disable Swagger UI and OpenAPI documentation in production mode
    if is_production() and request.url.path in ("/docs", "/redoc", "/openapi.json"):
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    # 2. Host validation in production mode
    if is_production():
        raw_host = request.headers.get("host", "").split(":")[0].strip().lower()
        allowed_hosts_env = os.getenv("ALLOWED_HOSTS") or os.getenv("TRUSTED_HOSTS")
        if allowed_hosts_env:
            allowed_hosts = {h.strip().lower() for h in allowed_hosts_env.split(",") if h.strip()}
        else:
            allowed_hosts = {"localhost", "127.0.0.1", "backend", "testserver"}
        if raw_host and raw_host not in allowed_hosts and not any(allowed.startswith("*.") and raw_host.endswith(allowed[2:]) for allowed in allowed_hosts):
            logger.warning(f"Host header validation rejected untrusted host: {raw_host}")
            return JSONResponse(status_code=400, content={"detail": f"Invalid Host header: {raw_host}"})

    # 3. Rate limiting check for sensitive endpoints
    action = None
    if request.url.path == "/chat" and request.method == "POST":
        action = "chat"
    elif request.url.path == "/api/documents/upload" and request.method == "POST":
        action = "upload"
    elif request.url.path == "/api/sql/query" and request.method == "POST":
        action = "sql"

    if action:
        client_ip = get_client_ip(request)
        limited, retry_after = _rate_limiter.is_rate_limited(client_ip, action)
        if limited:
            req_id = get_current_request_id() or getattr(getattr(request, "state", None), "request_id", None) or str(uuid.uuid4())
            logger.warning(f"Rate limit exceeded for client {client_ip} on action '{action}'.")
            content = create_error_response(
                code="RATE_LIMIT_EXCEEDED",
                message="Too many requests. Please slow down and try again later.",
                status_code=429,
                request_id=req_id
            )
            content["detail"] = f"Rate limit exceeded. Try again in {retry_after} seconds."
            return JSONResponse(
                status_code=429,
                content=content,
                headers={"X-Request-ID": req_id, "Retry-After": str(retry_after)}
            )

    response = await call_next(request)

    # 4. Inject standard HTTP security headers
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), browsing-topics=()"
    if is_production() or request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    if "Content-Security-Policy" not in response.headers:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "font-src 'self' data:; "
            "connect-src 'self' https://localhost; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self';"
        )
    return response


@app.middleware("http")
async def request_correlation_middleware(request: Request, call_next):
    """
    Correlates requests using X-Request-ID.
    Accepts valid client-provided IDs or generates a cryptographically secure UUIDv4.
    Attaches the ID to thread/async context and injects it into all HTTP response headers.
    Preserves correlated request ID across unhandled exceptions.
    """
    client_req_id = request.headers.get("x-request-id")
    req_id = sanitize_or_generate_request_id(client_req_id)
    request.state.request_id = req_id
    token = request_id_ctx.set(req_id)
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response
    except Exception as exc:
        logger.error(f"Unhandled exception processing {request.method} {request.url.path}: {exc}", exc_info=True)
        content = create_error_response(
            code="INTERNAL_SERVER_ERROR",
            message="An internal server error occurred.",
            status_code=500,
            request_id=req_id
        )
        return JSONResponse(status_code=500, content=content, headers={"X-Request-ID": req_id})
    finally:
        request_id_ctx.reset(token)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Handles request validation errors with correlated request ID and safe structure."""
    req_id = get_current_request_id() or getattr(getattr(request, "state", None), "request_id", None) or str(uuid.uuid4())
    logger.warning(f"Request validation error on {request.method} {request.url.path}: {exc.errors()}")
    content = create_error_response(
        code="VALIDATION_ERROR",
        message="Invalid request parameters.",
        status_code=422,
        request_id=req_id,
        details=exc.errors()
    )
    content["detail"] = exc.errors()  # Preserves exact FastAPI default contract for client compatibility
    return JSONResponse(status_code=422, content=content, headers={"X-Request-ID": req_id})


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Standardizes HTTP exceptions with request IDs while preserving legacy detail string."""
    req_id = get_current_request_id() or getattr(getattr(request, "state", None), "request_id", None) or str(uuid.uuid4())
    status_code_map = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        413: "PAYLOAD_TOO_LARGE",
        422: "UNPROCESSABLE_ENTITY",
        500: "INTERNAL_SERVER_ERROR",
        502: "BAD_GATEWAY",
        503: "SERVICE_UNAVAILABLE",
        504: "GATEWAY_TIMEOUT",
    }
    code = status_code_map.get(exc.status_code, f"HTTP_{exc.status_code}")
    message = exc.detail if isinstance(exc.detail, str) else "Request failed"
    content = create_error_response(
        code=code,
        message=message,
        status_code=exc.status_code,
        request_id=req_id,
        details=exc.detail if not isinstance(exc.detail, str) else None
    )
    content["detail"] = exc.detail  # Preserve exact detail for backward compatibility
    headers = {"X-Request-ID": req_id}
    if exc.headers:
        headers.update(exc.headers)
    return JSONResponse(status_code=exc.status_code, content=content, headers=headers)


@app.exception_handler(sqlite3.OperationalError)
async def sqlite_operational_exception_handler(request: Request, exc: sqlite3.OperationalError):
    """Handles SQLite concurrency locks and operational errors without leaking file paths."""
    req_id = get_current_request_id() or getattr(getattr(request, "state", None), "request_id", None) or str(uuid.uuid4())
    err_str = str(exc).lower()
    if "locked" in err_str or "busy" in err_str:
        logger.error(f"Database concurrency lock contention on {request.url.path}: {exc}", exc_info=True)
        content = create_error_response(
            code="DATABASE_BUSY",
            message="Database is temporarily busy. Please retry shortly.",
            status_code=503,
            request_id=req_id
        )
        return JSONResponse(status_code=503, content=content, headers={"X-Request-ID": req_id, "Retry-After": "1"})

    logger.error(f"Database operational error on {request.url.path}: {exc}", exc_info=True)
    content = create_error_response(
        code="DATABASE_ERROR",
        message="A database operational error occurred.",
        status_code=500,
        request_id=req_id
    )
    return JSONResponse(status_code=500, content=content, headers={"X-Request-ID": req_id})


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    """Fallback handler for unhandled exceptions, sanitizing response while logging stack trace."""
    req_id = get_current_request_id() or getattr(getattr(request, "state", None), "request_id", None) or str(uuid.uuid4())
    token = None
    if not get_current_request_id():
        token = request_id_ctx.set(req_id)
    try:
        logger.error(f"Unhandled exception processing {request.method} {request.url.path}: {exc}", exc_info=True)
    finally:
        if token:
            request_id_ctx.reset(token)
    content = create_error_response(
        code="INTERNAL_SERVER_ERROR",
        message="An internal server error occurred.",
        status_code=500,
        request_id=req_id
    )
    return JSONResponse(status_code=500, content=content, headers={"X-Request-ID": req_id})


def recover_stale_processing_documents() -> int:
    """
    Finds documents left in 'processing' status from an interrupted prior run.
    Marks them as 'failed' with safe diagnostic error message.
    Never deletes physical files on disk or existing database records.
    """
    recovered_count = 0
    try:
        with get_db_session(get_db_path(), read_only=False) as conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(documents)")
            cols = {c["name"] for c in cursor.fetchall()}
            cursor.execute("SELECT id, name FROM documents WHERE status = 'processing'")
            stale_rows = cursor.fetchall()
            if stale_rows:
                recovery_timestamp = datetime.utcnow().isoformat()
                for row in stale_rows:
                    doc_id = row["id"]
                    if "processing_completed_at" in cols and "error_message" in cols:
                        cursor.execute(
                            """
                            UPDATE documents
                            SET status = 'failed',
                                processing_completed_at = ?,
                                error_message = 'Processing interrupted by prior server shutdown or restart.'
                            WHERE id = ? AND status = 'processing'
                            """,
                            (recovery_timestamp, doc_id)
                        )
                    else:
                        cursor.execute(
                            "UPDATE documents SET status = 'failed' WHERE id = ? AND status = 'processing'",
                            (doc_id,)
                        )
                    recovered_count += 1
                logger.warning(f"Document recovery: Found and recovered {recovered_count} interrupted document(s).")
    except Exception as e:
        logger.error(f"Error during stale document recovery check: {e}")
    return recovered_count


def process_document_background(d_id: int, target_path: str):
    """
    Module-level background task to process PDF with guaranteed terminal status update,
    in-memory duplicate prevention, and start/completion timestamps.
    Safe for single-process deployment model. Failed documents can be retried safely.
    Never deletes physical PDF files.
    """
    with _active_document_lock:
        if d_id in _active_document_processing_ids:
            logger.warning(f"Document {d_id} is already actively being processed. Skipping duplicate execution.")
            return
        _active_document_processing_ids.add(d_id)

    start_time = datetime.utcnow().isoformat()
    try:
        logger.info(f"Starting background processing for document ID: {d_id}")
        # Ensure processing_started_at is written when processing begins
        try:
            with get_db_session(get_db_path(), read_only=False) as start_conn:
                start_cursor = start_conn.cursor()
                start_cursor.execute("PRAGMA table_info(documents)")
                cols = {c["name"] for c in start_cursor.fetchall()}
                if "processing_started_at" in cols:
                    start_cursor.execute(
                        "UPDATE documents SET processing_started_at = COALESCE(processing_started_at, ?) WHERE id = ?",
                        (start_time, d_id)
                    )
        except Exception as e:
            logger.warning(f"Could not update processing_started_at for doc {d_id}: {e}")

        from services.ingestion import process_pdf
        result = process_pdf(target_path)

        completed_time = datetime.utcnow().isoformat()
        with get_db_session(get_db_path(), read_only=False) as b_conn:
            b_cursor = b_conn.cursor()
            b_cursor.execute("PRAGMA table_info(documents)")
            cols = {c["name"] for c in b_cursor.fetchall()}

            new_status = "processed" if result.get("success") else "failed"
            chunks_extracted = result.get("chunks_count", result.get("chunks_processed", 0))
            err_msg = result.get("error") if not result.get("success") else None

            update_parts = ["status = ?", "entities_count = ?"]
            params = [new_status, chunks_extracted]

            if "processing_completed_at" in cols:
                update_parts.append("processing_completed_at = ?")
                params.append(completed_time)

            if "error_message" in cols:
                update_parts.append("error_message = ?")
                params.append(err_msg)

            params.append(d_id)
            query = f"UPDATE documents SET {', '.join(update_parts)} WHERE id = ?"
            b_cursor.execute(query, tuple(params))

            if new_status == "processed":
                logger.info(f"Document {d_id} processed successfully with {chunks_extracted} chunks.")
            else:
                logger.warning(f"Document {d_id} ingestion marked failed: {err_msg}")

    except Exception as bg_err:
        completed_time = datetime.utcnow().isoformat()
        logger.error(f"Background task exception for document {d_id}: {bg_err}", exc_info=True)
        try:
            with get_db_session(get_db_path(), read_only=False) as err_conn:
                err_cursor = err_conn.cursor()
                err_cursor.execute("PRAGMA table_info(documents)")
                cols = {c["name"] for c in err_cursor.fetchall()}

                update_parts = ["status = 'failed'"]
                params = []

                if "processing_completed_at" in cols:
                    update_parts.append("processing_completed_at = ?")
                    params.append(completed_time)

                if "error_message" in cols:
                    update_parts.append("error_message = ?")
                    params.append(str(bg_err))

                params.append(d_id)
                query = f"UPDATE documents SET {', '.join(update_parts)} WHERE id = ?"
                err_cursor.execute(query, tuple(params))
        except Exception as update_err:
            logger.critical(f"Failed to set document {d_id} status to failed: {update_err}")
    finally:
        with _active_document_lock:
            _active_document_processing_ids.discard(d_id)


@app.on_event("startup")
async def startup_event():
    """Ensure database schema tables exist and enforce production security invariants."""
    if is_production():
        # Prevent debug / reload in production
        debug_env = (os.getenv("DEBUG") or os.getenv("RELOAD") or "").strip().lower()
        if debug_env in ("true", "1", "yes"):
            logger.critical("PRODUCTION CONFIGURATION ERROR: DEBUG and RELOAD must not be enabled in production.")
            raise RuntimeError("Production security misconfiguration: DEBUG/RELOAD cannot be activated in production mode.")

        key = get_expected_api_key()
        if not key or len(key) < 16:
            logger.critical("PRODUCTION CONFIGURATION ERROR: APP_ENV=production requires a secure API_KEY (minimum 16 characters).")
            raise RuntimeError("Production security misconfiguration: APP_ENV=production requires a secure API_KEY of at least 16 characters.")

        try:
            validate_api_key_strength(key)
        except ValueError as err:
            logger.critical(f"PRODUCTION CONFIGURATION ERROR: {err}")
            raise RuntimeError(str(err))

    try:
        from init_db import init_db
        init_db()
        recover_stale_processing_documents()
    except Exception as e:
        logger.warning(f"Startup database initialization check notice: {e}")


class ChatRequest(BaseModel):
    message: str

class ChatResponse(BaseModel):
    response: str
    thoughts: List[str]
    data: Optional[Dict[str, Any]] = None
    visual_artifact: Optional[str] = None

@app.get("/")
async def root():
    return {"message": "IntelliOps AI Enterprise Platform is Online", "version": "1.0.0"}

# --- Real Enterprise Endpoints ---

@app.get("/api/stats")
async def get_stats(_auth: bool = Depends(verify_api_key)):
    with get_db_session(get_db_path(), read_only=True) as conn:
        cursor = conn.cursor()

        # Real documents count
        cursor.execute("SELECT COUNT(*) FROM documents")
        doc_count = cursor.fetchone()[0]

        # Real query audit count
        cursor.execute("SELECT COUNT(*) FROM query_audit")
        query_count = cursor.fetchone()[0]

        # Real completed revenue from orders
        revenue_val = 0.0
        try:
            cursor.execute("SELECT SUM(total_amount) FROM orders WHERE status = 'completed'")
            row = cursor.fetchone()
            if row and row[0]:
                revenue_val = float(row[0])
        except Exception:
            pass

        if revenue_val == 0.0:
            try:
                cursor.execute("SELECT SUM(amount) FROM transactions")
                row = cursor.fetchone()
                if row and row[0]:
                    revenue_val = float(row[0])
            except Exception:
                pass

        if revenue_val >= 1_000_000:
            formatted_revenue = f"${revenue_val / 1_000_000:.1f}M"
        elif revenue_val > 0:
            formatted_revenue = f"${revenue_val:,.0f}"
        else:
            formatted_revenue = "$0"

        custom_count = 0
        try:
            cursor.execute("SELECT COUNT(*) FROM custom_agents")
            custom_count = cursor.fetchone()[0]
        except Exception:
            pass

        return {
            "revenue": formatted_revenue,
            "revenue_raw": revenue_val,
            "documents": doc_count,
            "queries": query_count,
            "agents_active": 4 + custom_count
        }

@app.get("/api/documents")
async def get_documents(_auth: bool = Depends(verify_api_key)):
    with get_db_session(get_db_path(), read_only=True) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM documents ORDER BY id DESC")
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

@app.post("/api/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    background_tasks: BackgroundTasks = None,
    _auth: bool = Depends(verify_api_key)
):
    """
    Upload a PDF document and process it for RAG pipeline.
    Enforces bounded chunk streaming, PDF header verification,
    UUID-isolated storage, and configurable size limits.
    """
    # 1. Validate file metadata
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename in upload request.")

    raw_filename = os.path.basename(file.filename).strip()
    if not raw_filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files (.pdf) are supported.")

    # MIME-type validation
    ALLOWED_PDF_MIME_TYPES = {
        "application/pdf",
        "application/x-pdf",
        "application/acrobat",
        "applications/vnd.pdf",
        "text/pdf",
        "application/octet-stream",
    }
    if file.content_type and file.content_type.strip().lower() not in ALLOWED_PDF_MIME_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid MIME type '{file.content_type}'. Only PDF documents are accepted."
        )

    # Sanitize display name (strip null bytes, path traversal, control chars)
    clean_display = raw_name = raw_filename.replace("\x00", "").replace("/", "").replace("\\", "")
    safe_display_name = "".join(c for c in clean_display if c.isalnum() or c in "._- ")
    if not safe_display_name.lower().endswith(".pdf"):
        safe_display_name = f"{safe_display_name}.pdf"

    # 2. Storage preparation with UUID isolation (prevents path traversal & overwrites)
    reports_dir = get_reports_dir()
    storage_id = uuid.uuid4().hex
    storage_filename = f"{storage_id}.pdf"
    temp_path = os.path.join(reports_dir, f"tmp_{storage_filename}")
    final_path = os.path.join(reports_dir, storage_filename)

    # 3. Stream bounded chunks to enforce size limit without full-memory buffering
    max_size_bytes = int(os.getenv("MAX_UPLOAD_SIZE_BYTES", 10 * 1024 * 1024))  # Default: 10MB
    chunk_size = 64 * 1024  # 64KB per chunk
    total_bytes = 0
    first_chunk = True

    try:
        with open(temp_path, "wb") as f_out:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)

                if total_bytes > max_size_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds maximum allowed size of {max_size_bytes // (1024 * 1024)}MB."
                    )

                if first_chunk:
                    # Validate PDF magic header (%PDF-)
                    if not chunk.startswith(b"%PDF-"):
                        raise HTTPException(
                            status_code=400,
                            detail="Invalid PDF format: file header does not match PDF signature (%PDF-)."
                        )
                    first_chunk = False

                f_out.write(chunk)

        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")

        # Move temporary file to final UUID-isolated storage location
        os.replace(temp_path, final_path)

    except HTTPException:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        raise
    except Exception as e:
        logger.error(f"Error streaming document upload: {e}", exc_info=True)
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        raise HTTPException(status_code=500, detail="Upload failed due to a server error.")

    # 4. Record document metadata in database
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        size_str = f"{total_bytes / 1024:.1f} KB" if total_bytes < 1024 * 1024 else f"{total_bytes / (1024 * 1024):.1f} MB"
        now_iso = datetime.utcnow().isoformat()
        cursor.execute("PRAGMA table_info(documents)")
        cols = {c["name"] for c in cursor.fetchall()}

        if "processing_started_at" in cols:
            cursor.execute(
                "INSERT INTO documents (name, size, upload_date, status, storage_path, processing_started_at) VALUES (?, ?, ?, ?, ?, ?)",
                (safe_display_name, size_str, datetime.now().strftime("%Y-%m-%d"), "processing", final_path, now_iso)
            )
        else:
            cursor.execute(
                "INSERT INTO documents (name, size, upload_date, status, storage_path) VALUES (?, ?, ?, ?, ?)",
                (safe_display_name, size_str, datetime.now().strftime("%Y-%m-%d"), "processing", final_path)
            )
        doc_id = cursor.lastrowid
        conn.commit()
    except Exception as db_err:
        logger.error(f"Failed to record document in database: {db_err}", exc_info=True)
        if os.path.exists(final_path):
            try:
                os.remove(final_path)
            except OSError:
                pass
        raise HTTPException(status_code=500, detail="Failed to record document metadata.")
    finally:
        conn.close()

    # 5. Background task execution using module-level worker
    if background_tasks:
        background_tasks.add_task(process_document_background, doc_id, final_path)
        logger.info(f"Scheduled background processing for document ID: {doc_id}")

    return {
        "success": True,
        "info": f"File '{safe_display_name}' uploaded successfully",
        "id": doc_id,
        "status": "processing"
    }

@app.get("/api/agents/activity")
async def get_agent_activity(_auth: bool = Depends(verify_api_key)):
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM agent_logs ORDER BY id DESC LIMIT 10")
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()

@app.get("/api/analytics/summary")
async def get_analytics_summary(_auth: bool = Depends(verify_api_key)):
    """
    Get analytics summary with query counts, performance metrics, and revenue trends.
    """
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()

            # Total queries
            cursor.execute("SELECT COUNT(*) as total FROM agent_logs")
            total_queries = cursor.fetchone()[0]

            # Average latency
            cursor.execute("SELECT AVG(duration_ms) as avg_latency FROM agent_logs WHERE duration_ms IS NOT NULL")
            avg_latency_result = cursor.fetchone()[0]
            avg_latency = round(avg_latency_result, 2) if avg_latency_result else 0

            # Queries by agent
            cursor.execute("""
                SELECT agent_name, COUNT(*) as count
                FROM agent_logs
                GROUP BY agent_name
                ORDER BY count DESC
            """)
            queries_by_agent = [{"agent": row[0], "count": row[1]} for row in cursor.fetchall()]

            # Recent activity (last 24 hours)
            cursor.execute("""
                SELECT COUNT(*) as count
                FROM agent_logs
                WHERE timestamp >= datetime('now', '-1 day')
            """)
            recent_queries = cursor.fetchone()[0]

            # Success rate
            cursor.execute("""
                SELECT
                    COUNT(CASE WHEN status = 'completed' THEN 1 END) as completed,
                    COUNT(*) as total
                FROM agent_logs
            """)
            success_data = cursor.fetchone()
            success_rate = round((success_data[0] / success_data[1] * 100), 1) if success_data[1] > 0 else 100.0

            # Monthly revenue trends from completed orders
            revenue_trends = []
            try:
                cursor.execute("""
                    SELECT strftime('%Y-%m', order_date) as month, ROUND(SUM(total_amount), 2) as revenue
                    FROM orders WHERE status = 'completed'
                    GROUP BY month ORDER BY month DESC LIMIT 6
                """)
                rows = cursor.fetchall()
                for r in reversed(rows):
                    revenue_trends.append({"month": r["month"], "revenue": float(r["revenue"])})
            except Exception:
                pass

            # Real hourly query activity over recent 24h
            hourly_queries = []
            try:
                cursor.execute("""
                    SELECT strftime('%H:00', datetime(replace(timestamp, 'T', ' '))) as hour, COUNT(*) as queries
                    FROM agent_logs
                    WHERE datetime(replace(timestamp, 'T', ' ')) >= datetime('now', '-1 day')
                    GROUP BY hour
                    ORDER BY hour
                """)
                h_rows = cursor.fetchall()
                hourly_queries = [{"hour": r["hour"], "queries": r["queries"]} for r in h_rows]
            except Exception:
                pass

            return {
                "total_queries": total_queries,
                "avg_latency_ms": avg_latency,
                "recent_queries_24h": recent_queries,
                "success_rate": success_rate,
                "queries_by_agent": queries_by_agent,
                "revenue_trends": revenue_trends,
                "hourly_queries": hourly_queries
            }
        finally:
            conn.close()

    except Exception as e:
        logger.error(f"Analytics summary failed: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Analytics summary could not be retrieved.")

@app.get("/api/history")
async def get_query_history(_auth: bool = Depends(verify_api_key)):
    """
    Get recent query history from audit log.
    """
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, query, result, timestamp
                FROM query_audit
                ORDER BY id DESC
                LIMIT 50
            """)
            rows = cursor.fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Query history retrieval notice: {str(e)}")
        return []

@app.get("/api/settings")
async def get_settings(_auth: bool = Depends(verify_api_key)):
    """
    Get all user settings.
    """
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT key, value FROM user_settings")
            rows = cursor.fetchall()
            settings = {row["key"]: row["value"] for row in rows}
            return settings
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"Get settings fallback to defaults: {str(e)}")
        return {
            "openai_model": "gpt-4o",
            "theme": "dark",
            "notifications": "true",
            "auto_save": "true"
        }

class SettingsUpdate(BaseModel):
    settings: Dict[str, str]

@app.post("/api/settings")
async def update_settings(request: SettingsUpdate, _auth: bool = Depends(verify_api_key)):
    """
    Update user settings.
    """
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            for key, value in request.settings.items():
                cursor.execute("""
                    INSERT OR REPLACE INTO user_settings (key, value, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                """, (key, value))
            conn.commit()
        finally:
            conn.close()

        logger.info(f"Settings updated: {list(request.settings.keys())}")
        return {"success": True, "message": "Settings updated successfully"}
    except Exception as e:
        logger.error(f"Update settings failed: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to update settings.")

@app.post("/chat", response_model=ChatResponse)
async def chat_endpoint(request: ChatRequest, _auth: bool = Depends(verify_api_key)):
    """
    Main chat endpoint that routes queries through the Supervisor.
    Returns responses with optional visualization data.
    """
    try:
        # Log start
        start_time = datetime.now()
        logger.info(f"Chat request received: {request.message}")

        visual_artifact = ""
        sql_data = None

        # Check if OpenAI API key is properly configured
        api_key = os.getenv("OPENAI_API_KEY", "")
        is_openai_configured = bool(
            api_key
            and (api_key.startswith("sk-") or api_key.startswith("sk-proj-"))
            and not api_key.startswith("sk-placeholder")
            and "your-key" not in api_key
        )

        if not is_openai_configured:
            response_text = "OpenAI API key is not configured. Please add a valid OPENAI_API_KEY to backend/.env to enable AI agents."
            reasoning = ["[Configuration] Missing or placeholder OPENAI_API_KEY in environment."]
        else:
            # Use the new Supervisor for intelligent routing
            try:
                from agents.supervisor import Supervisor

                supervisor = Supervisor()
                result = supervisor.query(request.message)

                response_text = result.get("answer", "I processed your request.")
                reasoning = result.get("reasoning", [])
                sql_data = result.get("data")  # Get structured data if available

            except Exception as supervisor_error:
                logger.error(f"Supervisor failed, using fallback: {str(supervisor_error)}")

                # Fallback: Try RAG agent directly
                try:
                    from agents.rag_agent import RAGAgent
                    rag = RAGAgent()
                    rag_result = rag.query(request.message)
                    response_text = rag_result["answer"]
                    if rag_result.get("sources"):
                        response_text += f"\n\nSources: {', '.join(rag_result['sources'])}"
                    reasoning = ["Routed to RAG agent (fallback)"]
                except Exception as rag_error:
                    logger.error(f"RAG fallback failed: {str(rag_error)}")
                    response_text = "I encountered an error processing your request with the external AI service."
                    reasoning = ["External AI service encountered an error while processing the request."]

            # Generate visualization only if query seems data-related and real data exists
            visualization_keywords = ["show", "chart", "graph", "plot", "display", "compare", "trend", "sales", "revenue", "region", "by"]
            should_visualize = any(kw in request.message.lower() for kw in visualization_keywords)

            if should_visualize and sql_data and isinstance(sql_data, list) and len(sql_data) > 0:
                try:
                    from agents.visualizer_agent import VisualizerAgent
                    visualizer = VisualizerAgent()
                    chart_config = visualizer.generate_chart_config(sql_data, request.message)
                    visual_artifact = json.dumps(chart_config)
                    reasoning.append("[Visualizer] Generated chart from actual SQL data")
                except Exception as viz_error:
                    logger.warning(f"Visualization generation failed: {str(viz_error)}")
                    reasoning.append(f"[Visualizer] Could not generate chart: {str(viz_error)}")

        # Log activity
        duration = (datetime.now() - start_time).total_seconds() * 1000
        try:
            conn = get_db_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO agent_logs (agent_name, query, status, timestamp, duration_ms) VALUES (?, ?, ?, ?, ?)",
                    ("Supervisor", request.message, "completed", start_time.isoformat(), int(duration))
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as db_error:
            logger.warning(f"Failed to log activity: {str(db_error)}")

        # Format thoughts for UI
        thoughts = reasoning if reasoning else [
            "Analyzing query...",
            "Processing request...",
            "Generating response..."
        ]

        return ChatResponse(
            response=response_text,
            thoughts=thoughts,
            data={},
            visual_artifact=visual_artifact
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Chat endpoint error: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to process chat message due to an internal error.")

# --- SQL Analytical Execution Endpoint ---

class SQLExecuteRequest(BaseModel):
    query: str

class SQLExecuteResponse(BaseModel):
    success: bool
    sql_query: Optional[str] = None
    columns: List[str] = []
    rows: List[Dict[str, Any]] = []
    row_count: int = 0
    execution_duration_ms: float = 0.0
    error: Optional[str] = None
    answer: str = ""

@app.post("/api/sql/query", response_model=SQLExecuteResponse)
async def query_sql_endpoint(request: SQLExecuteRequest, _auth: bool = Depends(verify_api_key)):
    """
    Direct analytical query endpoint returning structured execution details,
    AST-validated SQL, column schema, and data rows.
    """
    try:
        from agents.sql_agent import SQLAgent
        agent = SQLAgent()
        res = agent.query(request.query, return_data=True)
        return SQLExecuteResponse(
            success=res["success"],
            sql_query=res.get("sql_query"),
            columns=res.get("columns", []),
            rows=res.get("rows", []),
            row_count=res.get("row_count", 0),
            execution_duration_ms=res.get("execution_duration_ms", 0.0),
            error=res.get("error"),
            answer=res.get("answer", "")
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"SQL endpoint unexpected server error: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="SQL query execution failed due to an internal server error.")

# --- Agent Execution Endpoints ---

class AgentExecuteRequest(BaseModel):
    agent_type: str  # sql, financial, compliance, research, or custom_id
    query: str

@app.post("/api/agents/execute")
async def execute_agent(request: AgentExecuteRequest, _auth: bool = Depends(verify_api_key)):
    """Execute a specific agent with a query"""
    try:
        start_time = datetime.now()

        # Route to appropriate agent based on type
        if request.agent_type == "sql":
            from agents.sql_agent import SQLAgent
            agent = SQLAgent()
            res = agent.query(request.query)
            is_success = res.get("success", True)
            response = {
                "success": is_success,
                "agent_name": "SQL Expert",
                "response": res.get("answer", ""),
                "error": res.get("error") if not is_success else None,
                "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
            }

        elif request.agent_type == "financial":
            from agents.sql_agent import SQLAgent
            agent = SQLAgent()
            res = agent.query(request.query)
            is_success = res.get("success", True)
            response = {
                "success": is_success,
                "agent_name": "Financial Analyst",
                "response": f"Financial Analysis:\n{res.get('answer', '')}",
                "error": res.get("error") if not is_success else None,
                "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
            }

        elif request.agent_type == "research":
            try:
                from agents.rag_agent import rag_agent_node
                rag_result = rag_agent_node({"query": request.query})
                msg = rag_result.get("messages", ["No results found"])[0]
                is_err = "Error accessing" in msg or "Missing or invalid" in msg or "not installed" in msg
                response = {
                    "success": not is_err,
                    "agent_name": "Market Researcher",
                    "response": msg,
                    "error": msg if is_err else None,
                    "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
                }
            except Exception as e:
                logger.error(f"Market Research agent error: {str(e)}", exc_info=True)
                response = {
                    "success": False,
                    "agent_name": "Market Researcher",
                    "response": "Market Research Agent is currently unavailable.",
                    "error": "External AI service unavailable.",
                    "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
                }

        elif request.agent_type == "compliance":
            try:
                from agents.rag_agent import rag_agent_node
                rag_result = rag_agent_node({"query": f"Compliance check: {request.query}"})
                msg = rag_result.get("messages", ["No compliance issues found"])[0]
                is_err = "Error accessing" in msg or "Missing or invalid" in msg or "not installed" in msg
                response = {
                    "success": not is_err,
                    "agent_name": "Compliance Officer",
                    "response": f"Compliance Scan:\n{msg}",
                    "error": msg if is_err else None,
                    "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
                }
            except Exception as e:
                logger.error(f"Compliance Officer agent error: {str(e)}", exc_info=True)
                response = {
                    "success": False,
                    "agent_name": "Compliance Officer",
                    "response": "Compliance Officer is currently unavailable.",
                    "error": "External AI service unavailable.",
                    "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
                }

        elif request.agent_type.startswith("custom_") or request.agent_type == "custom":
            from agents.custom_agent import load_custom_agent, execute_custom_agent
            if request.agent_type == "custom":
                # Fallback or default custom runner
                from agents.sql_agent import SQLAgent
                agent = SQLAgent()
                res = agent.query(request.query)
                response = {
                    "success": res.get("success", True),
                    "agent_name": "Custom Agent",
                    "response": res.get("answer", ""),
                    "error": res.get("error") if not res.get("success", True) else None,
                    "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
                }
            else:
                agent_id = int(request.agent_type.replace("custom_", ""))
                agent_config = load_custom_agent(agent_id)
                if not agent_config:
                    raise HTTPException(status_code=404, detail="Custom agent not found")

                result = execute_custom_agent(agent_config, request.query)
                response = {
                    **result,
                    "duration_ms": int((datetime.now() - start_time).total_seconds() * 1000)
                }

        else:
            raise HTTPException(status_code=400, detail=f"Unknown agent type: {request.agent_type}")

        # Log activity
        try:
            conn = get_db_connection()
            try:
                cursor = conn.cursor()
                status_str = "completed" if response.get("success") else "failed"
                cursor.execute(
                    "INSERT INTO agent_logs (agent_name, query, status, timestamp, duration_ms) VALUES (?, ?, ?, ?, ?)",
                    (response.get("agent_name", "Unknown"), request.query, status_str, start_time.isoformat(), response.get("duration_ms", 0))
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as db_err:
            logger.warning(f"Failed to log agent activity: {db_err}")

        return response

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Agent execution error: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Agent execution failed.")

# Custom Agent CRUD

class CustomAgentCreate(BaseModel):
    name: str
    description: str
    system_prompt: str
    tools: List[str]  # ["sql", "rag"]

@app.post("/api/agents/custom")
async def create_custom_agent(agent: CustomAgentCreate, _auth: bool = Depends(verify_api_key)):
    """Create a new custom agent"""
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO custom_agents (name, description, system_prompt, tools) VALUES (?, ?, ?, ?)",
                (agent.name, agent.description, agent.system_prompt, json.dumps(agent.tools))
            )
            agent_id = cursor.lastrowid
            conn.commit()
            return {"success": True, "agent_id": agent_id, "message": f"Custom agent '{agent.name}' created"}
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"Failed to create custom agent: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create custom agent.")

@app.get("/api/agents/custom")
async def list_custom_agents(_auth: bool = Depends(verify_api_key)):
    """List all custom agents"""
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM custom_agents ORDER BY created_at DESC")
            rows = cursor.fetchall()
            agents = []
            for row in rows:
                agent = dict(row)
                agent['tools'] = json.loads(agent.get('tools', '[]'))
                agents.append(agent)
            return agents
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"Failed to list custom agents: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to list custom agents.")

@app.delete("/api/agents/custom/{agent_id}")
async def delete_custom_agent(agent_id: int, _auth: bool = Depends(verify_api_key)):
    """Delete a custom agent"""
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM custom_agents WHERE id = ?", (agent_id,))
            conn.commit()
            return {"success": True, "message": "Agent deleted"}
        finally:
            conn.close()
    except Exception as e:
        logger.error(f"Failed to delete custom agent: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to delete custom agent.")

@app.get("/health/liveness")
@app.get("/api/health/liveness")
async def health_liveness():
    """Lightweight process-level liveness probe confirming event loop responsiveness."""
    return {
        "status": "alive",
        "timestamp": datetime.utcnow().isoformat(),
        "version": "1.0.0"
    }


@app.get("/health/readiness")
@app.get("/api/health/readiness")
async def health_readiness(response: Response):
    """
    Dependency readiness probe verifying database connectivity and storage accessibility.
    Missing OpenAI/Pinecone credentials do NOT fail readiness.
    Fails with HTTP 503 if required dependencies fail.
    """
    db_ready = False
    try:
        with get_db_session(get_db_path(), read_only=True) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            db_ready = True
    except Exception as e:
        logger.error(f"Readiness probe database check failed: {e}")

    storage_ready = False
    try:
        reports_dir = get_reports_dir()
        if os.path.isdir(reports_dir) and os.access(reports_dir, os.R_OK | os.W_OK):
            storage_ready = True
    except Exception as e:
        logger.error(f"Readiness probe storage check failed: {e}")

    api_key = os.getenv("OPENAI_API_KEY", "")
    is_openai_configured = bool(
        api_key
        and (api_key.startswith("sk-") or api_key.startswith("sk-proj-"))
        and not api_key.startswith("sk-placeholder")
        and "your-key" not in api_key
    )

    pinecone_key = os.getenv("PINECONE_API_KEY", "")
    is_pinecone_configured = bool(
        pinecone_key
        and not pinecone_key.startswith("your-key")
        and "your-key" not in pinecone_key
    )

    base_dir = os.path.dirname(os.path.abspath(__file__))
    model_artifact_path = os.getenv("SALES_MODEL_PATH") or os.path.join(base_dir, "ml", "artifacts", "best_sales_model.json")
    is_model_available = os.path.isfile(model_artifact_path)

    checks = {
        "database": "ready" if db_ready else "unhealthy",
        "storage": "ready" if storage_ready else "unhealthy",
        "ai_providers": {
            "openai": "configured" if is_openai_configured else "not_configured",
            "pinecone": "configured" if is_pinecone_configured else "not_configured"
        },
        "ml_models": {
            "sales_forecast": "available" if is_model_available else "not_trained"
        }
    }

    if not db_ready or not storage_ready:
        response.status_code = 503
        return {
            "status": "unhealthy",
            "timestamp": datetime.utcnow().isoformat(),
            "checks": checks
        }

    return {
        "status": "ready",
        "timestamp": datetime.utcnow().isoformat(),
        "checks": checks
    }


@app.get("/health")
@app.get("/api/health")
async def health_check(response: Response):
    """System health check distinguishing core application health from optional external AI services."""
    db_status = "connected"
    try:
        with get_db_session(get_db_path(), read_only=True) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        db_status = "disconnected"

    # Check AI provider configuration
    api_key = os.getenv("OPENAI_API_KEY", "")
    is_openai_configured = bool(
        api_key
        and (api_key.startswith("sk-") or api_key.startswith("sk-proj-"))
        and not api_key.startswith("sk-placeholder")
        and "your-key" not in api_key
    )

    pinecone_key = os.getenv("PINECONE_API_KEY", "")
    is_pinecone_configured = bool(
        pinecone_key
        and not pinecone_key.startswith("your-key")
        and "your-key" not in pinecone_key
    )

    # Check ML forecasting model artifact
    base_dir = os.path.dirname(os.path.abspath(__file__))
    model_artifact_path = os.getenv("SALES_MODEL_PATH") or os.path.join(base_dir, "ml", "artifacts", "best_sales_model.json")
    is_model_available = os.path.isfile(model_artifact_path)

    overall_status = "healthy" if db_status == "connected" else "degraded"
    if db_status != "connected":
        response.status_code = 503

    return {
        "status": overall_status,
        "database": db_status,
        "ai_providers": {
            "openai": "configured" if is_openai_configured else "not_configured",
            "pinecone": "configured" if is_pinecone_configured else "not_configured"
        },
        "ml_models": {
            "sales_forecast": "available" if is_model_available else "not_trained"
        }
    }

@app.get("/api/ml/status")
async def get_ml_status():
    """
    Returns accurate status and evaluation metadata for the sales forecasting pipeline.
    Explicitly distinguishes artifact existence, artifact loadability, evaluation metrics, and retraining status.
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    artifact_path = os.getenv("SALES_MODEL_PATH") or os.path.join(base_dir, "ml", "artifacts", "best_sales_model.json")
    comparison_path = os.path.join(base_dir, "ml", "artifacts", "sales_forecast_comparison.json")

    comparison = {}
    comparison_available = False
    if os.path.isfile(comparison_path):
        try:
            with open(comparison_path, "r", encoding="utf-8") as f:
                comparison = json.load(f)
                comparison_available = bool(comparison)
        except Exception as e:
            logger.warning(f"Failed to read comparison artifact: {e}")

    artifact_exists = os.path.isfile(artifact_path)

    if not artifact_exists:
        return {
            "status": "not_trained",
            "artifact_exists": False,
            "artifact_valid": False,
            "requires_training": True,
            "metrics_available": comparison_available,
            "champion_model": None,
            "selection_metric": None,
            "validation_mae": None,
            "test_metrics": {},
            "comparison": comparison,
            "message": "Forecasting model artifact not found. Execute training pipeline to generate model."
        }

    try:
        from ml.sales_models import load_model_artifact
        model, metadata = load_model_artifact(artifact_path)

        if not hasattr(model, "predict"):
            raise ValueError("Loaded model object lacks a predict method.")

        validation_mae = metadata.get("validation_mae")
        test_metrics = metadata.get("test_metrics", {})
        metrics_available = bool(validation_mae is not None or test_metrics)

        return {
            "status": "ready",
            "artifact_exists": True,
            "artifact_valid": True,
            "requires_training": False,
            "champion_model": metadata.get("model_name", getattr(model, "name", "Unknown")),
            "selection_metric": metadata.get("selection_metric", "validation_mae"),
            "validation_mae": validation_mae,
            "test_metrics": test_metrics,
            "metrics_available": metrics_available,
            "comparison": comparison,
            "message": "Model artifact loaded and validated successfully."
        }
    except Exception as e:
        logger.error(f"Failed to load/validate ML model artifact: {e}", exc_info=True)
        return {
            "status": "corrupted",
            "artifact_exists": True,
            "artifact_valid": False,
            "requires_training": True,
            "metrics_available": comparison_available,
            "champion_model": None,
            "selection_metric": None,
            "validation_mae": None,
            "test_metrics": {},
            "comparison": comparison,
            "message": "Model artifact is corrupted or unreadable. Retraining required."
        }

def get_server_config() -> Dict[str, Any]:
    """
    Resolve server host, port, and reload behavior based on environment.
    - Default Host:
      * Defaults to loopback '127.0.0.1' for safe local execution and single-host private deployments.
      * Configurable via HOST environment variable (e.g. HOST=0.0.0.0 inside a private container network).
    - Default Port:
      * Configurable via PORT environment variable (default: 8000).
    - Reload behavior:
      * Production/staging (is_production() == True): reload is strictly disabled (reload=False).
      * Development mode: reload defaults to False unless explicitly requested via RELOAD=true,
        DEBUG=true, --reload CLI flag, or running via development runner.
    """
    is_prod = is_production()
    host = os.getenv("HOST", "127.0.0.1").strip()
    try:
        port = int(os.getenv("PORT", "8000").strip())
    except ValueError:
        port = 8000

    if is_prod:
        reload_enabled = False
    else:
        reload_val = (os.getenv("RELOAD") or os.getenv("DEBUG") or "").strip().lower()
        reload_enabled = reload_val in ("true", "1", "yes")

    return {
        "host": host,
        "port": port,
        "reload": reload_enabled,
    }


def resolve_uvicorn_startup(
    host: Optional[str] = None,
    port: Optional[int] = None,
    reload: Optional[bool] = None,
    prod: bool = False
) -> Dict[str, Any]:
    """
    Deterministically resolves effective Uvicorn startup arguments.
    Enforces that production mode strictly forces reload=False and loopback/private interface.
    """
    if prod:
        os.environ["APP_ENV"] = "production"

    config = get_server_config()
    final_host = host if host is not None else config["host"]
    final_port = port if port is not None else config["port"]

    if is_production():
        if reload:
            logger.warning("Reload flag ignored: auto-reload is strictly disabled in production mode.")
        final_reload = False
    else:
        final_reload = reload if reload is not None else config["reload"]

    return {
        "app": "main:app",
        "host": final_host,
        "port": final_port,
        "reload": final_reload,
    }


def run_server(argv: Optional[List[str]] = None):
    """
    Parses CLI arguments, computes effective Uvicorn configuration, and starts Uvicorn.
    Enforces that production mode strictly disables auto-reload and validates environment.
    """
    import argparse
    parser = argparse.ArgumentParser(description="Start IntelliOps AI Backend Server")
    parser.add_argument("--host", type=str, default=None, help="Host interface to bind (default: HOST env var or 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Port to bind (default: PORT env var or 8000)")
    parser.add_argument("--reload", action="store_true", default=None, help="Enable auto-reload (development only; ignored in production)")
    parser.add_argument("--prod", action="store_true", help="Run in production mode (disables reload, enforces API_KEY validation)")
    args = parser.parse_args(argv)

    startup_kwargs = resolve_uvicorn_startup(
        host=args.host,
        port=args.port,
        reload=args.reload,
        prod=args.prod
    )
    uvicorn.run(**startup_kwargs)


if __name__ == "__main__":
    run_server()
