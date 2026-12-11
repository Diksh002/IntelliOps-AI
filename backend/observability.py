"""
IntelliOps AI — Production Reliability & Observability Module
Provides:
- Thread-safe request correlation with ContextVar
- Structured application logging with ISO-8601 timestamps and request IDs
- Automatic secret and sensitive data redaction filter
- Standardized, safe API error models
- SQLite concurrency configuration and session helpers
"""

import os
import re
import uuid
import logging
import sqlite3
import contextvars
from datetime import datetime
from typing import Optional, Any, Dict, Generator
from contextlib import contextmanager

# ---------------------------------------------------------------------------
# 1. Request Context & Correlation
# ---------------------------------------------------------------------------

# Thread-safe and async-safe request ID context variable
request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")

# Valid Request ID regex: 8 to 64 alphanumeric characters, underscores, hyphens, or periods
_VALID_REQUEST_ID_REGEX = re.compile(r"^[a-zA-Z0-9_\-\.]{8,64}$")


def get_current_request_id() -> str:
    """Returns the current request ID from context or an empty string."""
    return request_id_ctx.get()


def sanitize_or_generate_request_id(incoming_id: Optional[str] = None) -> str:
    """
    Validates and sanitizes a client-provided request ID.
    If valid format (8-64 safe characters), uses it; otherwise generates a new UUIDv4.
    """
    if incoming_id and isinstance(incoming_id, str):
        cleaned = incoming_id.strip()
        if _VALID_REQUEST_ID_REGEX.match(cleaned):
            return cleaned
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# 2. Secret Redaction & Structured Logging
# ---------------------------------------------------------------------------

# Patterns for sensitive tokens, passwords, and API keys
_SENSITIVE_PATTERNS = [
    # Bearer / Basic tokens
    (re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]{10,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Basic\s+)[A-Za-z0-9+/=]{10,}", re.IGNORECASE), r"\1[REDACTED]"),
    # OpenAI and Pinecone API keys
    (re.compile(r"sk-(?:proj-)?[A-Za-z0-9_\-]{20,}"), r"[REDACTED_API_KEY]"),
    (re.compile(r"pcsk_[A-Za-z0-9_\-]{20,}"), r"[REDACTED_PINECONE_KEY]"),
    # Common password, secret, and token assignments
    (re.compile(r"((?:password|passwd|secret|token|api_key|auth_key)\s*[:=]\s*['\"]?)(?!(?:Bearer|Basic)\s+)([^'\"\s&]+)(['\"]?)", re.IGNORECASE), r"\1[REDACTED]\3"),
]


def get_dynamic_secrets(extra_secrets: Optional[Any] = None) -> list:
    """
    Dynamically resolves sensitive keys from environment variables and callers at call time.
    Guarantees runtime changes to BACKEND_API_KEY or cloud credentials are immediately redacted.
    Sorts descending by string length so specific longer tokens are replaced before sub-tokens.
    """
    secrets_set = set()
    if extra_secrets:
        for s in extra_secrets:
            if s and isinstance(s, str) and len(s.strip()) >= 8:
                secrets_set.add(s.strip())

    for env_var in ("BACKEND_API_KEY", "API_KEY", "OPENAI_API_KEY", "PINECONE_API_KEY", "INTELLIOPS_API_KEY"):
        val = os.getenv(env_var)
        if val and isinstance(val, str) and len(val.strip()) >= 8:
            secrets_set.add(val.strip())

    return sorted(secrets_set, key=len, reverse=True)


def redact_text(text: str, extra_secrets: Optional[Any] = None) -> str:
    """
    Redacts secrets, Bearer/Basic authorization tokens, API keys, and credential strings
    from arbitrary text (including multiline exception tracebacks).
    """
    if not isinstance(text, str) or not text:
        return text

    result = text

    # Redact dynamically identified application secrets
    for secret in get_dynamic_secrets(extra_secrets):
        if secret in result:
            result = result.replace(secret, "[REDACTED_APP_KEY]")

    # Redact regex patterns
    for pattern, replacement in _SENSITIVE_PATTERNS:
        result = pattern.sub(replacement, result)

    return result


class SecretRedactionFilter(logging.Filter):
    """
    Logging filter that redacts sensitive credentials, authorization tokens,
    and API keys from log records before they are output.
    """

    def __init__(self, name: str = "", extra_secrets: Optional[list] = None):
        super().__init__(name)
        self.extra_secrets = [s.strip() for s in (extra_secrets or []) if s and len(s.strip()) >= 8]

    def redact_text(self, text: str) -> str:
        return redact_text(text, extra_secrets=self.extra_secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self.redact_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: self.redact_text(str(v)) if isinstance(v, str) else v for k, v in record.args.items()}
            elif isinstance(record.args, (list, tuple)):
                record.args = tuple(self.redact_text(str(a)) if isinstance(a, str) else a for a in record.args)
        if getattr(record, "exc_text", None):
            record.exc_text = self.redact_text(record.exc_text)
        return True


DEFAULT_LOG_FORMAT = "%(asctime)s.%(msecs)03d [%(levelname)s] [%(name)s] [req_id=%(request_id)s] %(message)s"
DEFAULT_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"


class StructuredLogFormatter(logging.Formatter):
    """
    Standard library logging formatter that injects timestamp, log level,
    logger name, correlated request ID, and ensures comprehensive secret redaction
    across messages, arguments, exception messages, and formatted tracebacks.
    """

    def __init__(self, fmt=None, datefmt=None, extra_secrets: Optional[list] = None):
        format_str = fmt or DEFAULT_LOG_FORMAT
        date_format_str = datefmt or DEFAULT_DATE_FORMAT
        super().__init__(fmt=format_str, datefmt=date_format_str)
        self.extra_secrets = extra_secrets or []

    def formatException(self, ei) -> str:
        formatted = super().formatException(ei)
        return redact_text(formatted, extra_secrets=self.extra_secrets)

    def formatStack(self, stack_info) -> str:
        formatted = super().formatStack(stack_info)
        return redact_text(formatted, extra_secrets=self.extra_secrets)

    def format(self, record: logging.LogRecord) -> str:
        # Resolve correlated request ID from ContextVar if not present on record
        if not hasattr(record, "request_id") or not record.request_id:
            record.request_id = get_current_request_id() or "-"
        formatted = super().format(record)
        return redact_text(formatted, extra_secrets=self.extra_secrets)


def configure_structured_logging(log_level: Optional[str] = None, extra_secrets: Optional[list] = None) -> None:
    """
    Configures consistent structured application logging across the backend.
    Uses Python standard library logging, avoiding duplicate handlers and ensuring
    Docker stdout/stderr compatibility.
    """
    effective_level = (log_level or os.getenv("LOG_LEVEL") or "INFO").strip().upper()
    numeric_level = getattr(logging, effective_level, logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    # Format: ISO-8601-like timestamp, level, logger name, request ID, message
    log_format = "%(asctime)s.%(msecs)03d [%(levelname)s] [%(name)s] [req_id=%(request_id)s] %(message)s"
    date_format = "%Y-%m-%dT%H:%M:%S"

    formatter = StructuredLogFormatter(fmt=log_format, datefmt=date_format, extra_secrets=extra_secrets)

    # Redaction filter with known secrets
    redaction_filter = SecretRedactionFilter(extra_secrets=extra_secrets)

    # Reconfigure root handler safely without duplicating handlers
    handler_found = False
    for handler in root_logger.handlers:
        if isinstance(handler, logging.StreamHandler):
            handler.setFormatter(formatter)
            handler.setLevel(numeric_level)
            # Remove any existing SecretRedactionFilter before adding to prevent duplicates
            handler.filters = [f for f in handler.filters if not isinstance(f, SecretRedactionFilter)]
            handler.addFilter(redaction_filter)
            handler_found = True

    if not handler_found:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        stream_handler.setLevel(numeric_level)
        stream_handler.addFilter(redaction_filter)
        root_logger.addHandler(stream_handler)


# ---------------------------------------------------------------------------
# 3. SQLite Concurrency & Reliability Helpers
# ---------------------------------------------------------------------------

DEFAULT_SQLITE_TIMEOUT = 30.0  # seconds
DEFAULT_SQLITE_BUSY_TIMEOUT_MS = 30000  # 30 seconds in milliseconds


def get_sqlite_timeout() -> float:
    """Resolves SQLite connection timeout in seconds."""
    try:
        return float(os.getenv("SQLITE_TIMEOUT", str(DEFAULT_SQLITE_TIMEOUT)).strip())
    except ValueError:
        return DEFAULT_SQLITE_TIMEOUT


def get_sqlite_busy_timeout_ms() -> int:
    """Resolves SQLite PRAGMA busy_timeout in milliseconds."""
    try:
        return int(os.getenv("SQLITE_BUSY_TIMEOUT_MS", str(DEFAULT_SQLITE_BUSY_TIMEOUT_MS)).strip())
    except ValueError:
        return DEFAULT_SQLITE_BUSY_TIMEOUT_MS


def configure_sqlite_connection(
    conn: sqlite3.Connection,
    read_only: bool = False,
    readonly: Optional[bool] = None
) -> sqlite3.Connection:
    """
    Applies operational reliability pragmas to an active SQLite connection:
    - Sets busy_timeout for concurrency contention handling
    - Enables foreign key referential integrity
    - Enforces query_only on read-only connections
    - Configures row factory
    Supports both read_only and readonly parameters for flexible API compatibility.
    """
    if readonly is not None:
        read_only = readonly

    conn.row_factory = sqlite3.Row
    busy_timeout_ms = get_sqlite_busy_timeout_ms()
    conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms};")

    if read_only:
        conn.execute("PRAGMA query_only = ON;")
    else:
        conn.execute("PRAGMA foreign_keys = ON;")

    # Journal mode: If explicitly requested via SQLITE_JOURNAL_MODE (e.g. 'wal'), apply it
    journal_mode = (os.getenv("SQLITE_JOURNAL_MODE") or "").strip().lower()
    if journal_mode and not read_only:
        try:
            conn.execute(f"PRAGMA journal_mode = {journal_mode};")
        except Exception as e:
            logging.getLogger(__name__).warning(f"Could not set journal_mode={journal_mode}: {e}")

    return conn


@contextmanager
def get_db_session(db_path: str, read_only: bool = False) -> Generator[sqlite3.Connection, None, None]:
    """
    Context manager for safe, leak-free SQLite connection management.
    Ensures commit on success, rollback on error, and guaranteed close in finally.
    """
    timeout = get_sqlite_timeout()
    if read_only:
        uri = f"file:{os.path.abspath(db_path)}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=timeout)
    else:
        conn = sqlite3.connect(os.path.abspath(db_path), timeout=timeout)

    configure_sqlite_connection(conn, read_only=read_only)
    try:
        yield conn
        if not read_only:
            conn.commit()
    except Exception:
        if not read_only:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 4. Standardized Safe API Error Representation
# ---------------------------------------------------------------------------

def create_error_response(
    code: str,
    message: str,
    status_code: int,
    request_id: Optional[str] = None,
    details: Optional[Any] = None
) -> Dict[str, Any]:
    """
    Builds a consistent, safe error dictionary.
    Includes both the modern structured 'error' object and the backward-compatible
    'detail' field expected by legacy frontend code and tests.
    """
    rid = request_id or get_current_request_id() or str(uuid.uuid4())
    error_payload: Dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": rid,
    }
    if details is not None:
        error_payload["details"] = details

    return {
        "error": error_payload,
        "detail": message,  # Backward compatibility for existing endpoints and assertions
    }

