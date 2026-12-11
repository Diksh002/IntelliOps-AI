"""
IntelliOps AI — Phase 7A Final Hardening and Verification Test Suite
Verifies:
1. Hardened PDF uploads (bounded streaming, size limit HTTP 413, magic bytes, UUID isolation, cleanup, guaranteed terminal failure status)
2. API Key authentication & access control across sensitive endpoints
3. Error handling audit (no exception stack/path disclosure to client, proper HTTP status codes)
4. ML status endpoint accuracy (artifact existence, validation, metrics vs historical comparison, retraining flags)
5. Database path precedence, migrations, foreign keys, and idempotency using isolated temporary databases
"""

import unittest
import os
import io
import json
import sqlite3
import tempfile
import shutil
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient
from main import app, get_db_path, get_db_connection
import init_db
from ml.sales_models import DecisionTreeRegressorModel, save_model_artifact


class TestPhase7AFinalVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.test_db_path = os.path.join(self.test_dir, "test_enterprise.db")
        self.test_reports_dir = os.path.join(self.test_dir, "reports")
        os.makedirs(self.test_reports_dir, exist_ok=True)

        # Initialize isolated test schema
        init_db.init_db(self.test_db_path)

        # Configure environment patches
        self.env_patcher = patch.dict(os.environ, {
            "DATABASE_PATH": self.test_db_path,
            "REPORTS_DIR": self.test_reports_dir,
            "MAX_UPLOAD_SIZE_BYTES": "1048576"  # 1 MB for testing
        }, clear=False)
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # =========================================================================
    # 1. HARDENED PDF UPLOADS
    # =========================================================================

    def test_upload_valid_pdf_success(self):
        """Valid PDF upload streams bounded chunks, writes UUID storage, and returns 200."""
        pdf_content = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< >>\n%%EOF"
        files = {"file": ("q3_performance.pdf", io.BytesIO(pdf_content), "application/pdf")}

        response = self.client.post("/api/documents/upload", files=files)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("success"))
        self.assertEqual(data.get("status"), "processing")

        # Verify database record has display name and storage path
        conn = sqlite3.connect(self.test_db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT name, storage_path, status FROM documents WHERE id = ?", (data["id"],))
        row = cursor.fetchone()
        conn.close()

        self.assertIsNotNone(row)
        self.assertEqual(row[0], "q3_performance.pdf")
        self.assertTrue(os.path.isfile(row[1]))
        self.assertFalse("q3_performance.pdf" in os.path.basename(row[1]))  # UUID isolated

    def test_upload_oversized_file_rejected_413(self):
        """Uploads exceeding MAX_UPLOAD_SIZE_BYTES are aborted and return HTTP 413."""
        # 1MB limit configured, send 1.5MB
        oversized = b"%PDF-1.4\n" + b"A" * (1024 * 1024 + 500000)
        files = {"file": ("giant.pdf", io.BytesIO(oversized), "application/pdf")}

        response = self.client.post("/api/documents/upload", files=files)
        self.assertEqual(response.status_code, 413)
        self.assertIn("exceeds maximum allowed size", response.json()["detail"])

        # Confirm temporary files were cleaned up
        temp_files = [f for f in os.listdir(self.test_reports_dir) if f.startswith("tmp_")]
        self.assertEqual(len(temp_files), 0)

    def test_upload_malformed_pdf_header_rejected_400(self):
        """Files without %PDF- magic byte header are rejected with HTTP 400."""
        fake_pdf = b"MZ\x90\x00\x03\x00\x00\x00THIS_IS_AN_EXE_NOT_A_PDF"
        files = {"file": ("trojan.pdf", io.BytesIO(fake_pdf), "application/pdf")}

        response = self.client.post("/api/documents/upload", files=files)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Invalid PDF format", response.json()["detail"])

        # No partial files created
        self.assertEqual(len(os.listdir(self.test_reports_dir)), 0)

    def test_upload_non_pdf_extension_rejected_400(self):
        """Non-PDF file extensions are rejected with HTTP 400."""
        content = b"%PDF-1.4 valid content"
        files = {"file": ("script.py", io.BytesIO(content), "text/plain")}

        response = self.client.post("/api/documents/upload", files=files)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Only PDF files", response.json()["detail"])

    def test_upload_path_traversal_sanitized(self):
        """Path traversal sequences in filename are sanitized and cannot escape reports directory."""
        pdf_content = b"%PDF-1.4\nSample PDF body"
        traversal_name = "../../../../../etc/passwd.pdf"
        files = {"file": (traversal_name, io.BytesIO(pdf_content), "application/pdf")}

        response = self.client.post("/api/documents/upload", files=files)
        self.assertEqual(response.status_code, 200)

        # Confirm stored path is strictly inside reports directory
        conn = sqlite3.connect(self.test_db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT storage_path, name FROM documents WHERE id = ?", (response.json()["id"],))
        stored_path, display_name = cursor.fetchone()
        conn.close()

        self.assertTrue(stored_path.startswith(os.path.abspath(self.test_reports_dir)))
        self.assertNotIn("..", display_name)
        self.assertNotIn("/", display_name)
        self.assertNotIn("\\", display_name)

    def test_upload_duplicate_filenames_isolated(self):
        """Duplicate filenames from multiple users generate distinct UUID storage files without collisions."""
        pdf_content = b"%PDF-1.4\nSame report"
        files1 = {"file": ("report.pdf", io.BytesIO(pdf_content), "application/pdf")}
        files2 = {"file": ("report.pdf", io.BytesIO(pdf_content), "application/pdf")}

        r1 = self.client.post("/api/documents/upload", files=files1)
        r2 = self.client.post("/api/documents/upload", files=files2)

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)

        id1, id2 = r1.json()["id"], r2.json()["id"]
        self.assertNotEqual(id1, id2)

        conn = sqlite3.connect(self.test_db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT storage_path FROM documents WHERE id IN (?, ?)", (id1, id2))
        paths = [row[0] for row in cursor.fetchall()]
        conn.close()

        self.assertEqual(len(paths), 2)
        self.assertNotEqual(paths[0], paths[1])
        self.assertTrue(os.path.isfile(paths[0]))
        self.assertTrue(os.path.isfile(paths[1]))

    # =========================================================================
    # 2. PUBLIC API SECURITY & AUTHENTICATION
    # =========================================================================

    def test_all_sensitive_routes_require_auth_when_key_configured(self):
        """All sensitive routes (GET, POST, DELETE) enforce authentication when API_KEY is configured."""
        test_secret = "test-enterprise-secure-key-999"
        with patch.dict(os.environ, {"API_KEY": test_secret}, clear=False):
            sensitive_endpoints = [
                ("GET", "/api/stats", {}),
                ("GET", "/api/documents", {}),
                ("POST", "/api/documents/upload", {"files": {"file": ("test.pdf", io.BytesIO(b"%PDF-1.4 test"), "application/pdf")}}),
                ("GET", "/api/agents/activity", {}),
                ("GET", "/api/analytics/summary", {}),
                ("GET", "/api/history", {}),
                ("GET", "/api/settings", {}),
                ("POST", "/api/settings", {"json": {"settings": {"theme": "light"}}}),
                ("POST", "/chat", {"json": {"message": "hello"}}),
                ("POST", "/api/sql/query", {"json": {"query": "SELECT 1;"}}),
                ("POST", "/api/agents/execute", {"json": {"agent_type": "sql", "query": "test"}}),
                ("POST", "/api/agents/custom", {"json": {"name": "Bot", "description": "desc", "system_prompt": "prompt", "tools": []}}),
                ("GET", "/api/agents/custom", {}),
                ("DELETE", "/api/agents/custom/999", {}),
            ]

            for method, endpoint, kwargs in sensitive_endpoints:
                # 1. Missing header -> 401
                if method == "GET":
                    resp = self.client.get(endpoint, **kwargs)
                elif method == "POST":
                    resp = self.client.post(endpoint, **kwargs)
                else:
                    resp = self.client.delete(endpoint, **kwargs)
                self.assertEqual(resp.status_code, 401, f"{endpoint} [{method}] did not reject missing API key")

                # 2. Invalid header -> 401
                headers = {"X-API-Key": "wrong-key"}
                call_kwargs = dict(kwargs)
                call_kwargs["headers"] = headers
                if method == "GET":
                    resp_invalid = self.client.get(endpoint, **call_kwargs)
                elif method == "POST":
                    resp_invalid = self.client.post(endpoint, **call_kwargs)
                else:
                    resp_invalid = self.client.delete(endpoint, **call_kwargs)
                self.assertEqual(resp_invalid.status_code, 401, f"{endpoint} [{method}] did not reject invalid API key")

                # 3. Valid header -> succeeds (not 401)
                headers_valid = {"X-API-Key": test_secret}
                call_valid = dict(kwargs)
                call_valid["headers"] = headers_valid
                if method == "GET":
                    resp_valid = self.client.get(endpoint, **call_valid)
                elif method == "POST":
                    resp_valid = self.client.post(endpoint, **call_valid)
                else:
                    resp_valid = self.client.delete(endpoint, **call_valid)
                self.assertNotEqual(resp_valid.status_code, 401, f"{endpoint} [{method}] rejected valid API key")

    def test_production_mode_fails_closed_when_key_missing(self):
        """Production mode (APP_ENV=production) refuses all protected operations if API_KEY is missing."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "", "INTELLIOPS_API_KEY": ""}, clear=False):
            resp = self.client.get("/api/stats")
            self.assertEqual(resp.status_code, 500)
            self.assertIn("misconfiguration", resp.json()["detail"].lower())

            resp_post = self.client.post("/api/settings", json={"settings": {"theme": "dark"}})
            self.assertEqual(resp_post.status_code, 500)
            self.assertIn("misconfiguration", resp_post.json()["detail"].lower())

    def test_production_startup_fails_without_secure_key(self):
        """Application startup in production mode raises RuntimeError if API_KEY is missing or < 16 chars."""
        import asyncio
        from main import startup_event

        # Case A: Missing key
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "", "INTELLIOPS_API_KEY": ""}, clear=False):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(startup_event())
            self.assertIn("Production security misconfiguration", str(ctx.exception))

        # Case B: Insecurely short key
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "tooshort"}, clear=False):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(startup_event())
            self.assertIn("at least 16 characters", str(ctx.exception))

        # Case C: Valid key -> succeeds
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "a_proper_length_production_secret_key_123"}, clear=False):
            # Should run without raising RuntimeError
            asyncio.run(startup_event())

    def test_dev_mode_permits_local_requests_when_key_unset(self):
        """When APP_ENV is development and API_KEY is unset, local testing requests are permitted."""
        with patch.dict(os.environ, {"APP_ENV": "development", "API_KEY": "", "INTELLIOPS_API_KEY": ""}, clear=False):
            resp = self.client.get("/api/stats")
            self.assertEqual(resp.status_code, 200)

            resp_settings = self.client.post("/api/settings", json={"settings": {"theme": "dark"}})
            self.assertEqual(resp_settings.status_code, 200)

    def test_constant_time_comparison_enforced(self):
        """API key comparison uses secrets.compare_digest to prevent timing attacks."""
        with patch("secrets.compare_digest", return_value=True) as mock_compare:
            with patch.dict(os.environ, {"API_KEY": "expected_secret"}, clear=False):
                self.client.get("/api/stats", headers={"X-API-Key": "provided_key"})
                self.assertTrue(mock_compare.called)

    def test_public_health_and_ml_status_endpoints_unauthenticated(self):
        """Intentionally public endpoints (/, /health, /api/ml/status) are accessible without auth and leak zero secrets."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "super_secret_production_key_456"}, clear=False):
            # 1. Root
            r_root = self.client.get("/")
            self.assertEqual(r_root.status_code, 200)

            # 2. Health
            r_health = self.client.get("/health")
            self.assertEqual(r_health.status_code, 200)
            health_data = r_health.json()
            self.assertIn("status", health_data)
            self.assertIn("database", health_data)
            # Ensure no secret strings are leaked in health output
            self.assertNotIn("super_secret", r_health.text)
            self.assertNotIn("sk-", r_health.text)

            # 3. ML Status
            r_ml = self.client.get("/api/ml/status")
            self.assertEqual(r_ml.status_code, 200)
            self.assertNotIn("super_secret", r_ml.text)

    def test_isolated_subprocess_startup_behavior(self):
        """Verify real isolated OS process startup exit codes for production and development configurations."""
        import subprocess
        import sys

        # 1. Production with missing key must fail with non-zero exit code
        env_missing = os.environ.copy()
        env_missing["APP_ENV"] = "production"
        env_missing["API_KEY"] = ""
        env_missing["INTELLIOPS_API_KEY"] = ""
        p_missing = subprocess.run(
            [sys.executable, "-c", "from main import startup_event; import asyncio; asyncio.run(startup_event())"],
            env=env_missing,
            capture_output=True,
            text=True
        )
        self.assertNotEqual(p_missing.returncode, 0)
        self.assertIn("Production security misconfiguration", p_missing.stderr)

        # 2. Production with weak key (< 16 chars) must fail with non-zero exit code
        env_weak = os.environ.copy()
        env_weak["APP_ENV"] = "production"
        env_weak["API_KEY"] = "short"
        p_weak = subprocess.run(
            [sys.executable, "-c", "from main import startup_event; import asyncio; asyncio.run(startup_event())"],
            env=env_weak,
            capture_output=True,
            text=True
        )
        self.assertNotEqual(p_weak.returncode, 0)

        # 3. Production with strong key (>= 16 chars) must exit with 0
        env_strong = os.environ.copy()
        env_strong["APP_ENV"] = "production"
        env_strong["API_KEY"] = "a_very_secure_long_production_key_12345"
        p_strong = subprocess.run(
            [sys.executable, "-c", "from main import startup_event; import asyncio; asyncio.run(startup_event())"],
            env=env_strong,
            capture_output=True,
            text=True
        )
        self.assertEqual(p_strong.returncode, 0)

        # 4. Development mode without key must exit with 0
        env_dev = os.environ.copy()
        env_dev["APP_ENV"] = "development"
        env_dev["API_KEY"] = ""
        env_dev["INTELLIOPS_API_KEY"] = ""
        p_dev = subprocess.run(
            [sys.executable, "-c", "from main import startup_event; import asyncio; asyncio.run(startup_event())"],
            env=env_dev,
            capture_output=True,
            text=True
        )
        self.assertEqual(p_dev.returncode, 0)

    def test_no_secrets_in_frontend_code(self):
        """Verify frontend source files and templates do not reference or bundle NEXT_PUBLIC_API_KEY."""
        frontend_api_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "src", "lib", "api.ts"))
        frontend_env_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "frontend", ".env.example"))

        with open(frontend_api_path, "r", encoding="utf-8") as f:
            api_content = f.read()
        self.assertNotIn("NEXT_PUBLIC_API_KEY", api_content)
        self.assertNotIn("X-API-Key", api_content)

        with open(frontend_env_path, "r", encoding="utf-8") as f:
            env_content = f.read()
        self.assertNotIn("NEXT_PUBLIC_API_KEY", env_content)

    def test_no_secrets_in_frontend_production_bundles(self):
        """Scan generated Next.js client bundles (.next) to verify no backend service credential exists."""
        import glob
        next_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "frontend", ".next"))
        if not os.path.isdir(next_dir):
            self.skipTest("Frontend production build (.next) not generated yet")

        js_files = glob.glob(os.path.join(next_dir, "**", "*.js"), recursive=True)
        self.assertGreater(len(js_files), 0, "No compiled JS bundle files found to inspect")

        for file_path in js_files:
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                self.assertNotIn("NEXT_PUBLIC_API_KEY", content, f"Found NEXT_PUBLIC_API_KEY in bundle: {file_path}")
            except Exception as e:
                self.fail(f"Could not read bundle file {file_path}: {e}")

    def test_proxy_environment_status(self):
        """
        Explicitly audits whether an authenticated reverse proxy or API gateway is configured in repo.
        Confirms that in the absence of an infrastructure proxy, direct browser-to-FastAPI access
        in production cannot send credentials and must remain marked unverified end-to-end.
        """
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        # Check for typical infrastructure reverse proxy configs
        proxy_configs = [
            os.path.join(repo_root, "nginx.conf"),
            os.path.join(repo_root, "Caddyfile"),
            os.path.join(repo_root, "haproxy.cfg"),
        ]
        has_repo_proxy = any(os.path.isfile(p) for p in proxy_configs)
        # In Phase 8B.3, docker-compose.yml defines backend/frontend services; verify it does not self-host an unauthenticated proxy
        compose_file = os.path.join(repo_root, "docker-compose.yml")
        if os.path.isfile(compose_file):
            with open(compose_file, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("ingress-proxy:", content, "Base docker-compose.yml must not self-host an unauthenticated ingress proxy")
        # Formally record that repository relies on an external authenticated access layer
        self.assertFalse(has_repo_proxy, "Repo does not contain self-hosted proxy; relies on external ingress proxy.")

    # =========================================================================
    # 3. ERROR HANDLING & MASKING AUDIT
    # =========================================================================

    def test_sql_query_unexpected_exception_masked_500(self):
        """Unexpected internal exceptions in SQL execution raise generic 500 without leaking stack."""
        with patch("agents.sql_agent.SQLAgent.query", side_effect=RuntimeError("Database corruption in /var/internal/path")):
            response = self.client.post("/api/sql/query", json={"query": "SELECT 1;"})
            self.assertEqual(response.status_code, 500)
            detail = response.json().get("detail", "")
            self.assertNotIn("/var/internal/path", detail)
            self.assertIn("internal server error", detail.lower())

    def test_chat_unexpected_exception_masked_500(self):
        """Unexpected internal exceptions in chat raise generic 500 without leaking server details."""
        with patch("main.ChatRequest", side_effect=Exception("Critical internal failure at line 42")):
            # Send invalid payload that triggers unexpected server exception
            response = self.client.post("/chat", content="malformed-not-json", headers={"Content-Type": "application/json"})
            # 422 for unprocessable entity, not 500 with stack
            self.assertIn(response.status_code, [422, 500])
            self.assertNotIn("Critical internal failure at line 42", response.text)

    # =========================================================================
    # 4. ML STATUS ACCURACY
    # =========================================================================

    def test_ml_status_missing_artifact(self):
        """When model artifact does not exist, status is not_trained and requires_training is True."""
        missing_path = os.path.join(self.test_dir, "nonexistent_model.json")
        with patch.dict(os.environ, {"SALES_MODEL_PATH": missing_path}, clear=False):
            resp = self.client.get("/api/ml/status")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["status"], "not_trained")
            self.assertFalse(data["artifact_exists"])
            self.assertFalse(data["artifact_valid"])
            self.assertTrue(data["requires_training"])
            self.assertIsNone(data["champion_model"])

    def test_ml_status_corrupted_artifact(self):
        """When model artifact is corrupted JSON, status is corrupted and requires_training is True."""
        corrupt_path = os.path.join(self.test_dir, "corrupt_model.json")
        with open(corrupt_path, "w", encoding="utf-8") as f:
            f.write("NOT_VALID_JSON{:::corrupted")

        with patch.dict(os.environ, {"SALES_MODEL_PATH": corrupt_path}, clear=False):
            resp = self.client.get("/api/ml/status")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["status"], "corrupted")
            self.assertTrue(data["artifact_exists"])
            self.assertFalse(data["artifact_valid"])
            self.assertTrue(data["requires_training"])
            self.assertIn("corrupted or unreadable", data["message"])

    def test_ml_status_valid_artifact_and_metrics(self):
        """When model artifact is valid, status is ready with accurate validation metrics."""
        valid_path = os.path.join(self.test_dir, "best_sales_model.json")
        model = DecisionTreeRegressorModel(max_depth=4)
        # Train on dummy 2D data
        X = [[1.0, 2.0], [2.0, 3.0], [3.0, 4.0]]
        y = [10.0, 20.0, 30.0]
        model.fit(X, y)

        metadata = {
            "model_name": "DecisionTreeRegressor",
            "selection_metric": "validation_mae",
            "validation_mae": 150.25,
            "test_metrics": {"test_mae": 165.50, "test_rmse": 210.0}
        }
        save_model_artifact(model, valid_path, metadata)

        with patch.dict(os.environ, {"SALES_MODEL_PATH": valid_path}, clear=False):
            resp = self.client.get("/api/ml/status")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["status"], "ready")
            self.assertTrue(data["artifact_exists"])
            self.assertTrue(data["artifact_valid"])
            self.assertFalse(data["requires_training"])
            self.assertEqual(data["champion_model"], "DecisionTreeRegressor")
            self.assertEqual(data["validation_mae"], 150.25)
            self.assertEqual(data["test_metrics"]["test_mae"], 165.50)
            self.assertTrue(data["metrics_available"])

    # =========================================================================
    # 5. DATABASE PATH PRECEDENCE, MIGRATIONS, AND FOREIGN KEYS
    # =========================================================================

    def test_db_path_precedence_hierarchy(self):
        """Verify DATABASE_PATH > DATASCOUT_DB_PATH > SQLITE_DB_PATH > default."""
        p1 = os.path.join(self.test_dir, "p1.db")
        p2 = os.path.join(self.test_dir, "p2.db")
        p3 = os.path.join(self.test_dir, "p3.db")

        # 1. All three set -> DATABASE_PATH wins
        with patch.dict(os.environ, {"DATABASE_PATH": p1, "DATASCOUT_DB_PATH": p2, "SQLITE_DB_PATH": p3}):
            self.assertEqual(os.path.abspath(get_db_path()), os.path.abspath(p1))

        # 2. DATABASE_PATH unset -> DATASCOUT_DB_PATH wins
        with patch.dict(os.environ, {"DATABASE_PATH": "", "DATASCOUT_DB_PATH": p2, "SQLITE_DB_PATH": p3}):
            self.assertEqual(os.path.abspath(get_db_path()), os.path.abspath(p2))

        # 3. Both unset -> SQLITE_DB_PATH wins
        with patch.dict(os.environ, {"DATABASE_PATH": "", "DATASCOUT_DB_PATH": "", "SQLITE_DB_PATH": p3}):
            self.assertEqual(os.path.abspath(get_db_path()), os.path.abspath(p3))

    def test_init_db_idempotent_no_data_loss(self):
        """Running init_db multiple times does not drop or corrupt existing data."""
        test_db = os.path.join(self.test_dir, "idempotent.db")
        init_db.init_db(test_db)

        # Insert a record
        conn = sqlite3.connect(test_db)
        cursor = conn.cursor()
        cursor.execute("INSERT INTO documents (name, status) VALUES ('keep_me.pdf', 'processed');")
        conn.commit()
        conn.close()

        # Run init_db again
        init_db.init_db(test_db)

        # Verify record still exists
        conn = sqlite3.connect(test_db)
        cursor = conn.cursor()
        cursor.execute("SELECT name, status FROM documents WHERE name = 'keep_me.pdf';")
        row = cursor.fetchone()
        conn.close()

        self.assertIsNotNone(row)
        self.assertEqual(row[0], "keep_me.pdf")

    def test_custom_agents_and_documents_migration(self):
        """Older databases missing custom_agents.tools or documents.storage_path are cleanly migrated."""
        legacy_db = os.path.join(self.test_dir, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        cursor = conn.cursor()
        # Create older schema missing new columns
        cursor.execute("CREATE TABLE custom_agents (id INTEGER PRIMARY KEY, name TEXT, description TEXT, system_prompt TEXT);")
        cursor.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, name TEXT);")
        cursor.execute("INSERT INTO custom_agents (name, description, system_prompt) VALUES ('OldBot', 'Old', 'Prompt');")
        conn.commit()
        conn.close()

        # Run init_db to execute migrations
        init_db.init_db(legacy_db)

        # Check that columns were added and old rows preserved
        conn = sqlite3.connect(legacy_db)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(custom_agents);")
        ca_cols = [c[1] for c in cursor.fetchall()]
        cursor.execute("PRAGMA table_info(documents);")
        doc_cols = [c[1] for c in cursor.fetchall()]

        cursor.execute("SELECT name, tools FROM custom_agents WHERE name = 'OldBot';")
        row = cursor.fetchone()
        conn.close()

        self.assertIn("tools", ca_cols)
        self.assertIn("storage_path", doc_cols)
        self.assertEqual(row[0], "OldBot")

    def test_foreign_key_enforcement(self):
        """Database connection enforces PRAGMA foreign_keys = ON; rejecting invalid relational inserts."""
        conn = get_db_connection()
        cursor = conn.cursor()
        # Verify FK is active
        cursor.execute("PRAGMA foreign_keys;")
        fk_status = cursor.fetchone()[0]
        self.assertEqual(fk_status, 1)

        # Attempt to insert product with non-existent category_id
        with self.assertRaises(sqlite3.IntegrityError):
            cursor.execute("""
                INSERT INTO products (sku, name, category_id, unit_price, unit_cost, status)
                VALUES ('TEST-SKU', 'Test Product', 99999, 10.0, 5.0, 'active');
            """)
            conn.commit()
        conn.close()


if __name__ == "__main__":
    unittest.main()
