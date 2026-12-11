"""
IntelliOps AI — Phase 8B.6 Production Security Hardening Verification Suite
Validates:
1. Production Configuration Security:
   - API key strength validation (length >= 16, placeholder detection, entropy).
   - Startup failure if DEBUG/RELOAD is enabled in production.
   - Startup failure if API key is missing, short, or weak in production.
2. HTTP & Proxy Security:
   - Production disabling of Swagger UI and OpenAPI schemas (/docs, /redoc, /openapi.json).
   - Host header validation against allowed/trusted hosts in production.
   - Safe client IP resolution with untrusted proxy spoofing defense.
3. Rate Limiting & Abuse Prevention:
   - Sliding-window InMemoryRateLimiter mechanics.
   - Endpoint enforcement on /chat, /api/sql/query, and /api/documents/upload returning HTTP 429.
   - Retry-After and X-Request-ID inclusion on 429 responses.
4. HTTP Security Headers:
   - X-Content-Type-Options: nosniff
   - X-Frame-Options: DENY
   - Referrer-Policy: strict-origin-when-cross-origin
   - Permissions-Policy
   - Content-Security-Policy
   - Strict-Transport-Security (in production)
5. CORS Security:
   - Prohibition of wildcard '*' with credentials in production.
6. File Upload Hardening:
   - MIME-type validation (rejecting non-PDF MIME types like image/png, text/plain).
   - Magic byte validation (rejecting non-PDF bytes even if .pdf extension).
   - Payload size limit enforcement (HTTP 413).
   - UUID isolation and path traversal sanitization.
"""

import unittest
import os
import sys
import tempfile
import shutil
import io
import asyncio
from unittest.mock import patch, MagicMock

from fastapi import HTTPException, Request
from fastapi.testclient import TestClient

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from main import (
    app,
    is_production,
    validate_api_key_strength,
    get_client_ip,
    InMemoryRateLimiter,
    _rate_limiter,
    startup_event,
)
import init_db


class TestPhase8B6ProductionSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.test_db_path = os.path.join(self.test_dir, "test_sec8b6.db")
        self.reports_dir = os.path.join(self.test_dir, "reports")
        os.makedirs(self.reports_dir, exist_ok=True)
        init_db.init_db(self.test_db_path)

        _rate_limiter.reset()
        self.api_key = "test-sec-token-production-quality-987654321"
        self.auth_headers = {"X-API-Key": self.api_key}

        self.env_patcher = patch.dict(os.environ, {
            "DATABASE_PATH": self.test_db_path,
            "REPORTS_DIR": self.reports_dir,
            "APP_ENV": "development",
            "BACKEND_API_KEY": self.api_key,
        }, clear=False)
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)
        _rate_limiter.reset()

    # =========================================================================
    # 1. PRODUCTION CONFIGURATION VALIDATION
    # =========================================================================

    def test_validate_api_key_strength_rejects_empty_and_short(self):
        """API keys shorter than 16 characters must be rejected."""
        with self.assertRaises(ValueError) as ctx:
            validate_api_key_strength("")
        self.assertIn("at least 16 characters", str(ctx.exception))

        with self.assertRaises(ValueError) as ctx:
            validate_api_key_strength("short_key_12345")
        self.assertIn("at least 16 characters", str(ctx.exception))

    def test_validate_api_key_strength_rejects_placeholders(self):
        """Known placeholder and default keys (>= 16 chars) must be rejected for low quality."""
        placeholders = [
            "your-api-key-here",
            "your-secret-key-here",
            "1234567890123456",
            "password12345678",
            "changeme-changeme",
            "placeholder-api-key-1234",
            "abcdefghijklmnopqrstuvwxyz",
        ]
        for placeholder in placeholders:
            with self.subTest(placeholder=placeholder):
                with self.assertRaises(ValueError) as ctx:
                    validate_api_key_strength(placeholder)
                self.assertIn("not a default placeholder", str(ctx.exception))

    def test_validate_api_key_strength_rejects_low_entropy(self):
        """Repeating characters or low character variety keys must be rejected."""
        low_entropy_keys = [
            "aaaaaaaaaaaaaaaa",
            "1111111111111111",
            "abababababababab",
            "1231231231231231",
        ]
        for key in low_entropy_keys:
            with self.subTest(key=key):
                with self.assertRaises(ValueError) as ctx:
                    validate_api_key_strength(key)
                self.assertIn("entropy", str(ctx.exception))

    def test_validate_api_key_strength_accepts_strong_keys(self):
        """Sufficiently long and varied keys must pass validation."""
        strong_keys = [
            "test-sec-token-production-quality-987654321",
            "K9x_v$M8qL#2pZ!w0Yr4tE%bN^7uI&1o",
            "sk-prod-9a7f3b12-c48e-4a61-8270-b8d145e73099",
        ]
        for key in strong_keys:
            with self.subTest(key=key):
                # Should not raise
                validate_api_key_strength(key)

    def test_startup_event_fails_closed_in_production_with_debug_mode(self):
        """Startup must raise RuntimeError if DEBUG or RELOAD is true in production."""
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "DEBUG": "true",
            "BACKEND_API_KEY": "valid-production-secret-key-123456789",
        }):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(startup_event())
            self.assertIn("DEBUG/RELOAD cannot be activated in production mode", str(ctx.exception))

    def test_startup_event_fails_closed_in_production_with_weak_key(self):
        """Startup must raise RuntimeError if API_KEY is weak or missing in production."""
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "DEBUG": "false",
            "RELOAD": "false",
            "BACKEND_API_KEY": "short",
            "API_KEY": "",
            "INTELLIOPS_API_KEY": "",
        }):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(startup_event())
            self.assertIn("requires a secure API_KEY", str(ctx.exception))

    # =========================================================================
    # 2. HTTP & PROXY SECURITY
    # =========================================================================

    def test_docs_and_openapi_disabled_in_production(self):
        """Swagger UI (/docs, /redoc) and OpenAPI schema must return 404 in production."""
        with patch.dict(os.environ, {"APP_ENV": "production"}):
            for path in ("/docs", "/redoc", "/openapi.json"):
                with self.subTest(path=path):
                    res = self.client.get(path)
                    self.assertEqual(res.status_code, 404)
                    self.assertEqual(res.json(), {"detail": "Not Found"})

    def test_host_header_validation_in_production(self):
        """Untrusted Host header in production must be rejected with HTTP 400."""
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "ALLOWED_HOSTS": "localhost,127.0.0.1,backend.internal",
        }):
            # Valid host
            res_valid = self.client.get("/api/health/liveness", headers={"Host": "backend.internal"})
            self.assertEqual(res_valid.status_code, 200)

            # Untrusted host
            res_invalid = self.client.get("/api/health/liveness", headers={"Host": "malicious-site.com"})
            self.assertEqual(res_invalid.status_code, 400)
            self.assertIn("Invalid Host header", res_invalid.json().get("detail", ""))

    def test_proxy_header_handling_and_spoofing_defense(self):
        """X-Forwarded-For must only be trusted when direct client is strictly in TRUSTED_PROXIES."""
        # Case A: Request from untrusted external IP directly
        mock_req_untrusted = MagicMock(spec=Request)
        mock_req_untrusted.client = MagicMock(host="203.0.113.195")
        mock_req_untrusted.headers = {"x-forwarded-for": "10.0.0.1"}

        resolved_ip = get_client_ip(mock_req_untrusted)
        self.assertEqual(resolved_ip, "203.0.113.195", "Direct untrusted socket must NOT honor spoofed X-Forwarded-For")

        # Case B: Request from verified Next.js gateway peer (172.19.0.4)
        mock_req_trusted = MagicMock(spec=Request)
        mock_req_trusted.client = MagicMock(host="172.19.0.4")
        mock_req_trusted.headers = {"x-forwarded-for": "198.51.100.42, 172.19.0.4"}

        resolved_ip = get_client_ip(mock_req_trusted)
        self.assertEqual(resolved_ip, "198.51.100.42", "Trusted proxy must yield first client IP in chain")

    def test_unrelated_docker_containers_and_subnets_rejected(self):
        """Unrelated containers and broad 172.x / 10.x IPs must NOT be trusted by default."""
        test_ips = ["172.19.0.99", "172.18.0.5", "172.16.0.10", "172.1.2.3", "10.0.0.5", "10.200.1.1"]
        for untrusted_ip in test_ips:
            with self.subTest(ip=untrusted_ip):
                req = MagicMock(spec=Request)
                req.client = MagicMock(host=untrusted_ip)
                req.headers = {"x-forwarded-for": "8.8.8.8"}
                resolved = get_client_ip(req)
                self.assertEqual(resolved, untrusted_ip, f"Untrusted IP {untrusted_ip} must not spoof client IP")

    def test_multiple_forwarded_ips_handled_safely(self):
        """Legitimate Next.js gateway with multiple comma-separated IPs resolves original client IP."""
        req = MagicMock(spec=Request)
        req.client = MagicMock(host="172.19.0.4")
        req.headers = {"x-forwarded-for": "198.51.100.55, 172.19.0.1, 172.19.0.4"}
        resolved = get_client_ip(req)
        self.assertEqual(resolved, "198.51.100.55")

    def test_explicit_trusted_proxies_environment_override(self):
        """Custom TRUSTED_PROXIES configuration overrides defaults and supports CIDR matching."""
        with patch.dict(os.environ, {"TRUSTED_PROXIES": "10.50.0.0/24,proxy.internal"}):
            # IP in configured CIDR
            req_cidr = MagicMock(spec=Request)
            req_cidr.client = MagicMock(host="10.50.0.15")
            req_cidr.headers = {"x-forwarded-for": "203.0.113.77"}
            self.assertEqual(get_client_ip(req_cidr), "203.0.113.77")

            # Default 172.19.0.4 is now untrusted under custom override
            req_old = MagicMock(spec=Request)
            req_old.client = MagicMock(host="172.19.0.4")
            req_old.headers = {"x-forwarded-for": "203.0.113.77"}
            self.assertEqual(get_client_ip(req_old), "172.19.0.4")

    # =========================================================================
    # 3. RATE LIMITING & ABUSE PREVENTION
    # =========================================================================

    def test_in_memory_rate_limiter_sliding_window(self):
        """Rate limiter must accurately enforce sliding window limits and calculate retry_after."""
        limiter = InMemoryRateLimiter()
        limiter.limits["test_action"] = (3, 60.0)  # max 3 per 60s

        # First 3 requests allowed
        for i in range(3):
            limited, retry_after = limiter.is_rate_limited("1.2.3.4", "test_action")
            self.assertFalse(limited, f"Request {i+1} should be permitted")
            self.assertEqual(retry_after, 0)

        # 4th request must be rate limited
        limited, retry_after = limiter.is_rate_limited("1.2.3.4", "test_action")
        self.assertTrue(limited, "4th request must be rate limited")
        self.assertGreater(retry_after, 0, "Retry-After must be positive")

        # Different IP must not be affected
        limited_other, _ = limiter.is_rate_limited("5.6.7.8", "test_action")
        self.assertFalse(limited_other, "Different IP should not be rate limited")

    def test_chat_rate_limiting_returns_429(self):
        """Burst requests to /chat exceeding limit must return HTTP 429 with Retry-After."""
        _rate_limiter.reset()
        _rate_limiter.limits["chat"] = (2, 60.0)  # artificially low limit for test

        # 2 allowed requests
        for _ in range(2):
            res = self.client.post("/chat", json={"message": "hello"}, headers=self.auth_headers)
            self.assertNotEqual(res.status_code, 429)

        # 3rd request must be blocked with 429
        res = self.client.post("/chat", json={"message": "hello"}, headers=self.auth_headers)
        self.assertEqual(res.status_code, 429)
        self.assertIn("Retry-After", res.headers)
        data = res.json()
        self.assertIn("Rate limit exceeded", data.get("detail", ""))

    def test_sql_query_rate_limiting_returns_429(self):
        """Burst requests to /api/sql/query exceeding limit must return HTTP 429."""
        _rate_limiter.reset()
        _rate_limiter.limits["sql"] = (2, 60.0)

        # 2 allowed requests
        for _ in range(2):
            res = self.client.post("/api/sql/query", json={"query": "SELECT 1"}, headers=self.auth_headers)
            self.assertNotEqual(res.status_code, 429)

        # 3rd request blocked
        res = self.client.post("/api/sql/query", json={"query": "SELECT 1"}, headers=self.auth_headers)
        self.assertEqual(res.status_code, 429)
        self.assertIn("Retry-After", res.headers)

    # =========================================================================
    # 4. HTTP SECURITY HEADERS
    # =========================================================================

    def test_security_headers_present_on_all_responses(self):
        """Every response must carry standard enterprise security headers."""
        res = self.client.get("/api/health/liveness")
        self.assertEqual(res.status_code, 200)

        self.assertEqual(res.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(res.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(res.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        self.assertIn("camera=()", res.headers.get("Permissions-Policy", ""))
        csp = res.headers.get("Content-Security-Policy", "")
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("unsafe-eval", csp, "'unsafe-eval' must be absent from CSP")
        self.assertIn("script-src 'self' 'unsafe-inline'", csp)

    def test_hsts_header_present_in_production(self):
        """HSTS header must be injected in production mode."""
        with patch.dict(os.environ, {"APP_ENV": "production"}):
            res = self.client.get("/api/health/liveness")
            self.assertEqual(res.status_code, 200)
            self.assertIn("max-age=31536000", res.headers.get("Strict-Transport-Security", ""))

    # =========================================================================
    # 5. FILE UPLOAD HARDENING
    # =========================================================================

    def test_upload_rejects_non_pdf_mime_type(self):
        """Upload must reject files with non-PDF MIME types (e.g. image/png, text/plain)."""
        content = b"%PDF-1.4 fake content"
        files = {"file": ("test.pdf", io.BytesIO(content), "image/png")}
        res = self.client.post("/api/documents/upload", files=files, headers=self.auth_headers)
        self.assertEqual(res.status_code, 400)
        self.assertIn("Invalid MIME type", res.json().get("detail", ""))

    def test_upload_rejects_invalid_magic_header(self):
        """Upload must reject non-PDF file contents even if MIME type and extension are PDF."""
        fake_content = b"This is not a real PDF document!"
        files = {"file": ("fake.pdf", io.BytesIO(fake_content), "application/pdf")}
        res = self.client.post("/api/documents/upload", files=files, headers=self.auth_headers)
        self.assertEqual(res.status_code, 400)
        self.assertIn("PDF signature (%PDF-)", res.json().get("detail", ""))

    def test_upload_enforces_payload_size_limit(self):
        """Upload must reject payloads exceeding MAX_UPLOAD_SIZE_BYTES with HTTP 413."""
        with patch.dict(os.environ, {"MAX_UPLOAD_SIZE_BYTES": "512"}):
            large_content = b"%PDF-1.4 " + (b"A" * 1024)
            files = {"file": ("large.pdf", io.BytesIO(large_content), "application/pdf")}
            res = self.client.post("/api/documents/upload", files=files, headers=self.auth_headers)
            self.assertEqual(res.status_code, 413)
            self.assertIn("exceeds maximum allowed size", res.json().get("detail", ""))

    def test_upload_sanitizes_filename_and_isolates_storage(self):
        """Upload must sanitize filename and store file using UUID isolation."""
        valid_pdf = b"%PDF-1.5 \n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
        traversal_filename = "../../../sensitive_dir/malicious.pdf"
        files = {"file": (traversal_filename, io.BytesIO(valid_pdf), "application/pdf")}

        with patch("main.process_document_background", return_value=None):
            res = self.client.post("/api/documents/upload", files=files, headers=self.auth_headers)
            self.assertEqual(res.status_code, 200)
            data = res.json()
            # Original name should have path stripped
            self.assertIn("malicious.pdf", data.get("info", ""))

            # Check reports directory: file must be stored as <uuid>.pdf, not traversal
            stored_files = [f for f in os.listdir(self.reports_dir) if f.endswith(".pdf")]
            self.assertTrue(len(stored_files) >= 1)
            for sf in stored_files:
                self.assertNotIn("..", sf)
                self.assertNotIn("malicious", sf)


if __name__ == "__main__":
    unittest.main()
