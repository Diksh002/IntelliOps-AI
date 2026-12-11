"""
Test Suite: Phase 8B.5 Production Reliability & Observability
Validates structured logging, secret redaction, request correlation (X-Request-ID),
SQLite connection safety and timeouts, background document recovery, concurrency guards,
and liveness/readiness health probes.
"""

import unittest
import os
import sys
import tempfile
import sqlite3
import logging
import uuid
import json
import threading
import time
import io
from unittest.mock import patch, MagicMock

# Ensure backend directory is in sys.path
backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from observability import (
    request_id_ctx,
    get_current_request_id,
    sanitize_or_generate_request_id,
    SecretRedactionFilter,
    StructuredLogFormatter,
    configure_sqlite_connection,
    get_db_session,
    create_error_response,
    get_sqlite_timeout,
)
from init_db import init_db
from main import (
    app,
    recover_stale_processing_documents,
    process_document_background,
    _active_document_processing_ids,
    _active_document_lock,
)
from fastapi.testclient import TestClient


class TestRequestCorrelation(unittest.TestCase):
    """Verifies X-Request-ID generation, validation, and context propagation."""

    def test_sanitize_valid_request_ids(self):
        valid_ids = [
            "req-12345678",
            "trace_id_abcdef123",
            "client.request.id.42",
            str(uuid.uuid4()),
            "a" * 64,
        ]
        for val in valid_ids:
            sanitized = sanitize_or_generate_request_id(val)
            self.assertEqual(sanitized, val, f"Valid request ID was unexpectedly modified: {val}")

    def test_sanitize_invalid_request_ids_generates_uuid(self):
        invalid_ids = [
            "",
            None,
            "short",              # < 8 chars
            "a" * 65,             # > 64 chars
            "id with spaces 123", # contains space
            "id;inject<script>",  # special chars
            "id\nwith\rnewlines",
        ]
        for val in invalid_ids:
            sanitized = sanitize_or_generate_request_id(val)
            self.assertNotEqual(sanitized, val, f"Invalid request ID was not rejected: {val}")
            # Ensure it generates a valid UUIDv4
            parsed = uuid.UUID(sanitized, version=4)
            self.assertIsNotNone(parsed)

    def test_request_id_contextvar_isolation(self):
        """Verifies ContextVar isolation across distinct threads."""
        results = {}

        def thread_worker(tid: str):
            token = request_id_ctx.set(f"req-worker-{tid}")
            time.sleep(0.01)
            results[tid] = get_current_request_id()
            request_id_ctx.reset(token)

        t1 = threading.Thread(target=thread_worker, args=("alpha",))
        t2 = threading.Thread(target=thread_worker, args=("beta",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(results["alpha"], "req-worker-alpha")
        self.assertEqual(results["beta"], "req-worker-beta")
        # Main thread context should remain unaffected
        self.assertEqual(get_current_request_id(), "")


class TestStructuredLoggingAndRedaction(unittest.TestCase):
    """Verifies structured log formatting and secret redaction."""

    def setUp(self):
        self.filter = SecretRedactionFilter()

    def test_redact_authorization_header(self):
        record = logging.LogRecord(
            name="test", level=logging.INFO, pathname=__file__, lineno=1,
            msg="Request with Authorization: Bearer sk-1234567890abcdef1234567890 and Basic YWRtaW46c2VjcmV0",
            args=(), exc_info=None
        )
        self.filter.filter(record)
        self.assertNotIn("sk-1234567890abcdef1234567890", record.msg)
        self.assertNotIn("YWRtaW46c2VjcmV0", record.msg)
        self.assertIn("Authorization: Bearer [REDACTED]", record.msg)
        self.assertIn("Basic [REDACTED]", record.msg)

    def test_redact_openai_and_pinecone_keys(self):
        openai_key = "sk-proj-" + "a" * 32
        pinecone_key = "pcsk_" + "b" * 32
        record = logging.LogRecord(
            name="test", level=logging.ERROR, pathname=__file__, lineno=1,
            msg=f"Failed connection using {openai_key} and vector store {pinecone_key}",
            args=(), exc_info=None
        )
        self.filter.filter(record)
        self.assertNotIn(openai_key, record.msg)
        self.assertNotIn(pinecone_key, record.msg)
        self.assertIn("[REDACTED_API_KEY]", record.msg)

    def test_redact_configured_backend_api_key(self):
        with patch.dict(os.environ, {"BACKEND_API_KEY": "super_secret_test_key_999"}):
            filter_with_key = SecretRedactionFilter()
            record = logging.LogRecord(
                name="test", level=logging.WARNING, pathname=__file__, lineno=1,
                msg="Matched configured key super_secret_test_key_999 in trace",
                args=(), exc_info=None
            )
            filter_with_key.filter(record)
            self.assertNotIn("super_secret_test_key_999", record.msg)
            self.assertIn("[REDACTED_APP_KEY]", record.msg)

    def test_structured_log_formatter_output(self):
        formatter = StructuredLogFormatter()
        token = request_id_ctx.set("req-test-trace-888")
        try:
            record = logging.LogRecord(
                name="test.logger", level=logging.INFO, pathname=__file__, lineno=42,
                msg="Operational health check passed.", args=(), exc_info=None
            )
            formatted = formatter.format(record)
            self.assertIn("[req_id=req-test-trace-888]", formatted)
            self.assertIn("test.logger", formatted)
            self.assertIn("INFO", formatted)
            self.assertIn("Operational health check passed.", formatted)
        finally:
            request_id_ctx.reset(token)

    def test_exception_traceback_secret_redaction_in_emitted_logs(self):
        """Verifies secrets in exception messages and formatted tracebacks are redacted from log streams."""
        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        handler.setFormatter(StructuredLogFormatter())
        logger = logging.getLogger("test_tb_redaction")
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)

        raw_secret_key = "sk-proj-" + "supersecretopenai1234567890abcdef"
        try:
            raise ValueError(f"Connection failed to https://api.openai.com using {raw_secret_key}")
        except Exception:
            logger.error("API error encountered during processing", exc_info=True)

        emitted = log_stream.getvalue()
        self.assertNotIn(raw_secret_key, emitted, "Secret API key leaked in exception traceback!")
        self.assertIn("[REDACTED_API_KEY]", emitted)
        self.assertIn("ValueError", emitted)
        self.assertIn("API error encountered during processing", emitted)

    def test_dynamically_changed_backend_api_key_redaction(self):
        """Verifies runtime changes to BACKEND_API_KEY are redacted at logging time."""
        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        handler.setFormatter(StructuredLogFormatter())
        logger = logging.getLogger("test_dynamic_key_redaction")
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)

        dynamic_secret = "dynamic_runtime_backend_key_77777"
        with patch.dict(os.environ, {"BACKEND_API_KEY": dynamic_secret}):
            logger.warning(f"Connecting with auth key {dynamic_secret}")
            try:
                raise RuntimeError(f"Database auth error with {dynamic_secret}")
            except Exception:
                logger.error("Unhandled error", exc_info=True)

        emitted = log_stream.getvalue()
        self.assertNotIn(dynamic_secret, emitted, "Dynamic BACKEND_API_KEY leaked in log output!")
        self.assertIn("[REDACTED_APP_KEY]", emitted)

    def test_bearer_and_basic_auth_emitted_log_redaction(self):
        """Verifies Bearer and Basic credentials are redacted in emitted log lines."""
        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        handler.setFormatter(StructuredLogFormatter())
        logger = logging.getLogger("test_auth_redaction")
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)

        logger.info("Forwarding Authorization: Bearer secret-bearer-token-1234567890")
        logger.info("Header Authorization: Basic dGVzdHVzZXI6c3VwZXJzZWNyZXRwYXNz")

        emitted = log_stream.getvalue()
        self.assertNotIn("secret-bearer-token-1234567890", emitted)
        self.assertNotIn("dGVzdHVzZXI6c3VwZXJzZWNyZXRwYXNz", emitted)
        self.assertIn("Authorization: Bearer [REDACTED]", emitted)
        self.assertIn("Authorization: Basic [REDACTED]", emitted)

    def test_multiline_traceback_and_pinecone_key_redaction(self):
        """Verifies multiline exception tracebacks containing Pinecone keys are redacted."""
        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        handler.setFormatter(StructuredLogFormatter())
        logger = logging.getLogger("test_pinecone_tb_redaction")
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)

        pinecone_key = "pcsk_" + "supersecretpineconekey9876543210"
        try:
            raise ConnectionError(f"Pinecone vector index connection failed: {pinecone_key}\nHost: app.pinecone.io")
        except Exception:
            logger.error("Vector index error", exc_info=True)

        emitted = log_stream.getvalue()
        self.assertNotIn(pinecone_key, emitted)
        self.assertIn("[REDACTED_PINECONE_KEY]", emitted)


class TestSQLiteReliability(unittest.TestCase):
    """Verifies SQLite connection configuration, timeout pragmas, and leak-free sessions."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "test_reliability.db")
        init_db(self.db_path)

    def tearDown(self):
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_connection_pragmas_configured(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn = configure_sqlite_connection(conn)
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA busy_timeout;")
            busy_timeout = cursor.fetchone()[0]
            self.assertEqual(busy_timeout, 30000)

            cursor.execute("PRAGMA foreign_keys;")
            foreign_keys = cursor.fetchone()[0]
            self.assertEqual(foreign_keys, 1)
        finally:
            conn.close()

    def test_readonly_connection_enforces_query_only(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn = configure_sqlite_connection(conn, readonly=True)
        try:
            cursor = conn.cursor()
            with self.assertRaises(sqlite3.OperationalError):
                cursor.execute("INSERT INTO documents (name) VALUES ('unauthorized.pdf');")
        finally:
            conn.close()

    def test_get_db_session_commits_on_success(self):
        with get_db_session(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO documents (name, status) VALUES ('session_test.pdf', 'processed');"
            )

        # Verify record was committed and connection was closed
        verify_conn = sqlite3.connect(self.db_path)
        try:
            cursor = verify_conn.cursor()
            cursor.execute("SELECT name, status FROM documents WHERE name = 'session_test.pdf';")
            row = cursor.fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "session_test.pdf")
            self.assertEqual(row[1], "processed")
        finally:
            verify_conn.close()

    def test_get_db_session_rolls_back_on_exception(self):
        try:
            with get_db_session(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "INSERT INTO documents (name, status) VALUES ('rollback_test.pdf', 'processing');"
                )
                raise RuntimeError("Simulated failure inside transaction")
        except RuntimeError:
            pass

        # Verify transaction was rolled back
        verify_conn = sqlite3.connect(self.db_path)
        try:
            cursor = verify_conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM documents WHERE name = 'rollback_test.pdf';")
            count = cursor.fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            verify_conn.close()


class TestBackgroundDocumentRecoveryAndConcurrency(unittest.TestCase):
    """Verifies startup stale document recovery and duplicate concurrency guard."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "test_recovery.db")
        init_db(self.db_path)

    def tearDown(self):
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    def test_recover_stale_processing_documents(self):
        """Interrupted documents stuck in 'processing' must be marked 'failed' safely."""
        conn = sqlite3.connect(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO documents (name, status) VALUES ('interrupted_doc_1.pdf', 'processing');"
            )
            cursor.execute(
                "INSERT INTO documents (name, status) VALUES ('interrupted_doc_2.pdf', 'processing');"
            )
            cursor.execute(
                "INSERT INTO documents (name, status) VALUES ('already_completed.pdf', 'processed');"
            )
            conn.commit()
        finally:
            conn.close()

        with patch.dict(os.environ, {"DATABASE_PATH": self.db_path}):
            recovered = recover_stale_processing_documents()
            self.assertEqual(recovered, 2)

        # Verify database state after recovery
        verify_conn = sqlite3.connect(self.db_path)
        verify_conn.row_factory = sqlite3.Row
        try:
            cursor = verify_conn.cursor()
            cursor.execute("SELECT * FROM documents ORDER BY id ASC;")
            rows = cursor.fetchall()
            self.assertEqual(len(rows), 3)

            # First interrupted document
            self.assertEqual(rows[0]["name"], "interrupted_doc_1.pdf")
            self.assertEqual(rows[0]["status"], "failed")
            self.assertIsNotNone(rows[0]["processing_completed_at"])
            self.assertIn("prior server shutdown", rows[0]["error_message"])

            # Second interrupted document
            self.assertEqual(rows[1]["name"], "interrupted_doc_2.pdf")
            self.assertEqual(rows[1]["status"], "failed")

            # Completed document remained untouched
            self.assertEqual(rows[2]["name"], "already_completed.pdf")
            self.assertEqual(rows[2]["status"], "processed")
        finally:
            verify_conn.close()

    def test_duplicate_concurrency_guard_skips_active_document(self):
        """Document processing concurrency guard prevents simultaneous processing of the same ID."""
        doc_id = 9999
        with _active_document_lock:
            _active_document_processing_ids.add(doc_id)

        try:
            # Calling process_document_background while doc_id is in _active_document_processing_ids
            # should immediately return without attempting ingestion
            with patch("services.ingestion.process_pdf") as mock_ingest:
                process_document_background(doc_id, "/dummy/path.pdf")
                mock_ingest.assert_not_called()
        finally:
            with _active_document_lock:
                _active_document_processing_ids.discard(doc_id)

    def test_document_processing_lifecycle_and_timestamps(self):
        """Verifies start timestamp, completion timestamp, chunk count, and terminal status."""
        conn = sqlite3.connect(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO documents (name, status) VALUES ('test_lifecycle.pdf', 'processing');"
            )
            doc_id = cursor.lastrowid
            conn.commit()
        finally:
            conn.close()

        with patch.dict(os.environ, {"DATABASE_PATH": self.db_path}):
            # Mock process_pdf to simulate successful ingestion
            with patch("services.ingestion.process_pdf", return_value={"success": True, "chunks_count": 5}):
                process_document_background(doc_id, "/dummy/test_lifecycle.pdf")

            verify_conn = sqlite3.connect(self.db_path)
            verify_conn.row_factory = sqlite3.Row
            try:
                cursor = verify_conn.cursor()
                cursor.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
                row = cursor.fetchone()
                self.assertEqual(row["status"], "processed")
                self.assertEqual(row["entities_count"], 5)
                self.assertIsNotNone(row["processing_started_at"])
                self.assertIsNotNone(row["processing_completed_at"])
                self.assertIsNone(row["error_message"])
            finally:
                verify_conn.close()

    def test_failed_document_processing_records_error_and_preserves_file(self):
        """Verifies processing failure updates status to 'failed', records error message, and retains file."""
        dummy_file = os.path.join(self.temp_dir.name, "important_contract.pdf")
        with open(dummy_file, "w") as f:
            f.write("dummy pdf content")

        conn = sqlite3.connect(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO documents (name, status, storage_path) VALUES ('important_contract.pdf', 'processing', ?);",
                (dummy_file,)
            )
            doc_id = cursor.lastrowid
            conn.commit()
        finally:
            conn.close()

        with patch.dict(os.environ, {"DATABASE_PATH": self.db_path}):
            with patch("services.ingestion.process_pdf", return_value={"success": False, "error": "Invalid PDF magic byte"}):
                process_document_background(doc_id, dummy_file)

            verify_conn = sqlite3.connect(self.db_path)
            verify_conn.row_factory = sqlite3.Row
            try:
                cursor = verify_conn.cursor()
                cursor.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
                row = cursor.fetchone()
                self.assertEqual(row["status"], "failed")
                self.assertIn("Invalid PDF magic byte", row["error_message"])
                self.assertIsNotNone(row["processing_completed_at"])
                # File must NOT be deleted
                self.assertTrue(os.path.exists(dummy_file))
            finally:
                verify_conn.close()


class TestObservabilityAPIEndpoints(unittest.TestCase):
    """Verifies liveness, readiness, X-Request-ID propagation, and structured error responses."""

    def setUp(self):
        self.client = TestClient(app)

    def test_liveness_endpoint(self):
        response = self.client.get("/health/liveness")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "alive")
        self.assertIn("timestamp", data)
        self.assertIn("version", data)

    def test_readiness_endpoint_healthy(self):
        response = self.client.get("/health/readiness")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "ready")
        self.assertIn("checks", data)
        self.assertEqual(data["checks"]["database"], "ready")
        self.assertEqual(data["checks"]["storage"], "ready")
        self.assertIn("ai_providers", data["checks"])

    def test_api_prefixed_health_endpoints(self):
        """Verifies /api/health/liveness and /api/health/readiness endpoints."""
        live_res = self.client.get("/api/health/liveness")
        self.assertEqual(live_res.status_code, 200)
        self.assertEqual(live_res.json()["status"], "alive")

        ready_res = self.client.get("/api/health/readiness")
        self.assertEqual(ready_res.status_code, 200)
        self.assertEqual(ready_res.json()["status"], "ready")

    def test_readiness_fails_503_on_db_disconnect(self):
        """Readiness probe must return HTTP 503 when the database fails."""
        with patch("main.get_db_session") as mock_session:
            mock_session.side_effect = sqlite3.OperationalError("disk error")
            res = self.client.get("/health/readiness")
            self.assertEqual(res.status_code, 503)
            data = res.json()
            self.assertEqual(data["status"], "unhealthy")
            self.assertEqual(data["checks"]["database"], "unhealthy")

    def test_readiness_fails_503_on_storage_failure(self):
        """Readiness probe must return HTTP 503 when storage directory is unwriteable."""
        with patch("os.access", return_value=False):
            res = self.client.get("/health/readiness")
            self.assertEqual(res.status_code, 503)
            data = res.json()
            self.assertEqual(data["status"], "unhealthy")
            self.assertEqual(data["checks"]["storage"], "unhealthy")

    def test_unhandled_exception_correlation_lifecycle(self):
        """
        Verifies unhandled 500 exceptions preserve client X-Request-ID across
        middleware, error log, response header, and JSON error payload, and reset context after.
        """
        client = TestClient(app, raise_server_exceptions=False)
        custom_id = "test-custom-trace-unhandled-999"

        with patch("main.get_db_session") as mock_conn:
            mock_conn.side_effect = RuntimeError("Critical unexpected crash in handler!")
            res = client.get("/api/documents", headers={"X-Request-ID": custom_id})

            self.assertEqual(res.status_code, 500)
            self.assertEqual(res.headers.get("x-request-id"), custom_id)
            body = res.json()
            self.assertIn("error", body)
            self.assertEqual(body["error"]["code"], "INTERNAL_SERVER_ERROR")
            self.assertEqual(body["error"]["request_id"], custom_id)
            self.assertNotIn("Critical unexpected crash", body["error"]["message"])

        # ContextVar must be reset after request lifecycle
        self.assertEqual(get_current_request_id(), "")

    def test_request_id_injected_in_response_headers(self):
        client_req_id = "custom-test-req-id-777"
        response = self.client.get("/health/liveness", headers={"X-Request-ID": client_req_id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("x-request-id"), client_req_id)

    def test_auto_generated_request_id_when_omitted(self):
        response = self.client.get("/health/liveness")
        self.assertEqual(response.status_code, 200)
        req_id = response.headers.get("x-request-id")
        self.assertIsNotNone(req_id)
        # Ensure it's a valid UUID
        parsed = uuid.UUID(req_id, version=4)
        self.assertIsNotNone(parsed)

    def test_structured_error_response_backward_compatibility(self):
        """Standardized error responses include both error object and backward-compatible detail field."""
        res = create_error_response(
            code="TEST_ERROR",
            message="Detailed diagnostic message.",
            status_code=400,
            request_id="req-test-999"
        )
        self.assertIn("error", res)
        self.assertEqual(res["error"]["code"], "TEST_ERROR")
        self.assertEqual(res["error"]["message"], "Detailed diagnostic message.")
        self.assertEqual(res["error"]["request_id"], "req-test-999")
        self.assertEqual(res["detail"], "Detailed diagnostic message.")


if __name__ == "__main__":
    unittest.main()
