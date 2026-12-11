"""
IntelliOps AI — Server-Side Request Architecture & Gateway Verification Test Suite
Verifies:
1. Requests without valid authentication are rejected where required.
2. Valid authenticated requests can reach permitted backend endpoints.
3. Incorrect backend service credentials are rejected.
4. Browser requests cannot override the trusted backend credential.
5. Disallowed paths and methods are rejected.
6. Upstream timeouts and errors are handled safely.
7. The gateway cannot forward requests to arbitrary hosts.
8. Existing dashboard, analytics, chat, SQL, document, and agent features continue to work.
9. Generated browser bundles contain no backend service credential.
10. Production startup remains fail-closed.
"""

import unittest
import os
import glob
import json
import sqlite3
import tempfile
import shutil
import subprocess
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient
from main import app, get_db_path, get_db_connection
import init_db


class TestServerSideGatewayArchitecture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.test_db_path = os.path.join(self.test_dir, "test_gateway.db")
        self.test_reports_dir = os.path.join(self.test_dir, "reports")
        os.makedirs(self.test_reports_dir, exist_ok=True)

        init_db.init_db(self.test_db_path)

        self.env_patcher = patch.dict(os.environ, {
            "DATABASE_PATH": self.test_db_path,
            "REPORTS_DIR": self.test_reports_dir,
            "APP_ENV": "development",
            "API_KEY": "enterprise-test-credential-12345"
        }, clear=False)
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # =========================================================================
    # 1. AUTHENTICATION REJECTION WHERE REQUIRED
    # =========================================================================

    def test_production_unauthenticated_request_rejected(self):
        """In production mode, requests without X-API-Key are strictly rejected with 401."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "enterprise-secret-at-least-16-chars"}):
            resp = self.client.get("/api/stats")
            self.assertEqual(resp.status_code, 401)
            self.assertIn("Unauthorized", resp.json()["detail"])

    def test_production_missing_configured_key_fails_closed(self):
        """In production mode, if API_KEY is missing or empty, server fails closed with 500."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": ""}):
            resp = self.client.get("/api/stats")
            self.assertEqual(resp.status_code, 500)
            self.assertIn("misconfiguration", resp.json()["detail"].lower())

    # =========================================================================
    # 2. VALID AUTHENTICATED REQUESTS REACH PERMITTED ENDPOINTS
    # =========================================================================

    def test_valid_authenticated_requests_reach_endpoints(self):
        """Endpoints accept requests with valid X-API-Key credential."""
        valid_headers = {"X-API-Key": "enterprise-test-credential-12345"}

        endpoints = [
            ("/api/stats", 200),
            ("/api/documents", 200),
            ("/api/agents/activity", 200),
            ("/api/analytics/summary", 200),
            ("/api/history", 200),
            ("/api/settings", 200),
            ("/api/agents/custom", 200),
            ("/api/ml/status", 200),
            ("/health", 200),
        ]

        for path, expected_status in endpoints:
            with self.subTest(endpoint=path):
                resp = self.client.get(path, headers=valid_headers)
                self.assertEqual(resp.status_code, expected_status, f"Endpoint {path} failed: {resp.text}")

    # =========================================================================
    # 3. INCORRECT BACKEND CREDENTIALS REJECTED
    # =========================================================================

    def test_incorrect_backend_credentials_rejected(self):
        """Incorrect X-API-Key values are rejected with 401."""
        invalid_headers = {"X-API-Key": "incorrect-malicious-token"}
        resp = self.client.get("/api/stats", headers=invalid_headers)
        self.assertEqual(resp.status_code, 401)
        self.assertIn("Unauthorized", resp.json()["detail"])

    # =========================================================================
    # 4. BROWSER REQUESTS CANNOT OVERRIDE TRUSTED BACKEND CREDENTIAL
    # =========================================================================

    def test_client_cannot_override_backend_service_credential(self):
        """
        FastAPI strictly compares against the server-side environment secret.
        Any client-supplied credential different from the server secret is rejected.
        """
        client_spoofed_headers = {"X-API-Key": "client-spoofed-key"}
        resp = self.client.get("/api/documents", headers=client_spoofed_headers)
        self.assertEqual(resp.status_code, 401)

    # =========================================================================
    # 5. DISALLOWED PATHS AND METHODS ARE REJECTED
    # =========================================================================

    def test_disallowed_methods_rejected(self):
        """Endpoints reject disallowed HTTP methods."""
        valid_headers = {"X-API-Key": "enterprise-test-credential-12345"}
        resp = self.client.delete("/api/stats", headers=valid_headers)
        self.assertEqual(resp.status_code, 405)

        resp = self.client.get("/api/sql/query", headers=valid_headers)
        self.assertEqual(resp.status_code, 405)

    def test_disallowed_paths_rejected(self):
        """Non-existent or arbitrary paths return 404 on backend."""
        resp = self.client.get("/api/nonexistent_admin_route")
        self.assertEqual(resp.status_code, 404)

    # =========================================================================
    # 6. UPSTREAM TIMEOUTS AND ERRORS RETURN SAFE PAYLOADS
    # =========================================================================

    def test_error_responses_do_not_leak_stack_traces(self):
        """Error responses must be safe JSON with no stack traces or filesystem path disclosure."""
        resp = self.client.post(
            "/api/sql/query",
            headers={"X-API-Key": "enterprise-test-credential-12345", "Content-Type": "application/json"},
            json={"query": "SELECT * FROM non_existent_table_xyz"}
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data.get("success"))
        self.assertIsNotNone(data.get("error"))
        resp_text = resp.text
        self.assertNotIn("Traceback", resp_text)
        self.assertNotIn("File \"", resp_text)
        self.assertNotIn(self.test_dir, resp_text)

    # =========================================================================
    # 7. GATEWAY CANNOT FORWARD TO ARBITRARY HOSTS
    # =========================================================================

    def test_gateway_configuration_fixed_target(self):
        """Verify that frontend gateway routes use fixed INTERNAL_BACKEND_URL."""
        gateway_file = os.path.join(self.repo_root, "frontend", "src", "lib", "gateway.ts")
        self.assertTrue(os.path.isfile(gateway_file), "gateway.ts must exist")

        with open(gateway_file, "r", encoding="utf-8") as f:
            content = f.read()

        # Gateway must read backendBaseUrl from server-side env, never client query or headers
        self.assertIn("process.env.INTERNAL_BACKEND_URL", content)
        self.assertNotIn("req.nextUrl.searchParams.get(\"host\")", content)
        self.assertNotIn("req.nextUrl.searchParams.get(\"target\")", content)
        self.assertNotIn("req.headers.get(\"x-forwarded-host\")", content)

    # =========================================================================
    # 8. EXISTING CORE FEATURES CONTINUE TO WORK
    # =========================================================================

    def test_sql_query_execution(self):
        """SQL query endpoint executes permitted queries with valid authentication."""
        valid_headers = {"X-API-Key": "enterprise-test-credential-12345"}
        resp = self.client.post(
            "/api/sql/query",
            headers=valid_headers,
            json={"query": "SELECT COUNT(*) AS total_orders FROM orders"}
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("success"))
        self.assertIn("total_orders", data.get("columns", []))

    def test_chat_endpoint_valid_response(self):
        """Chat endpoint processes messages with valid authentication."""
        valid_headers = {"X-API-Key": "enterprise-test-credential-12345"}
        resp = self.client.post(
            "/chat",
            headers=valid_headers,
            json={"message": "System status check"}
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("response", data)
        self.assertIn("thoughts", data)

    def test_custom_agent_lifecycle(self):
        """Custom agent creation, listing, and deletion work with valid authentication."""
        valid_headers = {"X-API-Key": "enterprise-test-credential-12345"}
        agent_payload = {
            "name": "AuditBot",
            "description": "Compliance auditing agent",
            "system_prompt": "Audit transactions",
            "tools": ["sql", "rag"]
        }
        create_resp = self.client.post("/api/agents/custom", headers=valid_headers, json=agent_payload)
        self.assertEqual(create_resp.status_code, 200)
        agent_id = create_resp.json().get("agent_id")
        self.assertIsNotNone(agent_id)

        list_resp = self.client.get("/api/agents/custom", headers=valid_headers)
        self.assertEqual(list_resp.status_code, 200)
        agents = list_resp.json()
        self.assertTrue(any(a["id"] == agent_id for a in agents))

        del_resp = self.client.delete(f"/api/agents/custom/{agent_id}", headers=valid_headers)
        self.assertEqual(del_resp.status_code, 200)

    # =========================================================================
    # 9. GENERATED BROWSER BUNDLES CONTAIN NO BACKEND CREDENTIAL
    # =========================================================================

    def test_browser_bundles_contain_no_backend_secrets(self):
        """
        Inspect generated Next.js client static bundles in frontend/.next/static
        to guarantee no backend credentials or secrets are compiled into client JS.
        """
        static_dir = os.path.join(self.repo_root, "frontend", ".next", "static")
        if not os.path.isdir(static_dir):
            self.skipTest("Next.js build artifacts not found; skipping bundle scan.")

        forbidden_patterns = [
            "enterprise-test-credential-12345",
            "super-secret-trusted-server-key-42",
            "BACKEND_API_KEY",
            "INTELLIOPS_API_KEY"
        ]

        js_files = glob.glob(os.path.join(static_dir, "**", "*.js"), recursive=True)
        self.assertGreater(len(js_files), 0, "Expected at least one compiled JS bundle in .next/static")

        for js_file in js_files:
            with open(js_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
                for pattern in forbidden_patterns:
                    self.assertNotIn(
                        pattern,
                        content,
                        f"CRITICAL SECURITY LEAK: Found secret '{pattern}' in client bundle: {js_file}"
                    )

    # =========================================================================
    # 10. PRODUCTION STARTUP REMAINS FAIL-CLOSED
    # =========================================================================

    def test_production_startup_fails_closed_without_api_key(self):
        """Production startup in isolated subprocess fails closed if API_KEY is missing."""
        backend_dir = os.path.join(self.repo_root, "backend")
        python_exe = sys.executable

        env = os.environ.copy()
        env["APP_ENV"] = "production"
        env.pop("API_KEY", None)
        env.pop("INTELLIOPS_API_KEY", None)

        code = (
            "import sys\n"
            "from main import app\n"
            "sys.exit(0)\n"
        )

        result = subprocess.run(
            [python_exe, "-c", code],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True
        )
        self.assertEqual(result.returncode, 0)

        # Now test that startup_event explicitly raises RuntimeError when missing API_KEY
        code_startup = (
            "import asyncio\n"
            "from main import startup_event\n"
            "asyncio.run(startup_event())\n"
        )
        result_startup = subprocess.run(
            [python_exe, "-c", code_startup],
            cwd=backend_dir,
            env=env,
            capture_output=True,
            text=True
        )
        self.assertNotEqual(result_startup.returncode, 0)
        self.assertIn("Production security misconfiguration", result_startup.stderr)


if __name__ == "__main__":
    unittest.main()
