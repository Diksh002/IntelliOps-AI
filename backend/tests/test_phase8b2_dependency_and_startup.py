"""
IntelliOps AI — Phase 8B.2 Dependency & Startup Reproducibility Verification Suite
Verifies:
1. Deterministic precedence: BACKEND_API_KEY -> API_KEY -> INTELLIOPS_API_KEY.
2. Identical key resolution between startup validation and request authentication.
3. Fail-secure resolution for conflicting environment variables (e.g. APP_ENV vs ENVIRONMENT).
4. Direct Uvicorn invocation interception: verifies effective arguments passed to uvicorn.run().
5. Zero secret leakage in error responses or logs under invalid or misconfigured authentication.
6. Dependency manifest audit: checks presence of python-multipart, pytest, sqlglot in requirements.txt.
7. Forecasting zero-dependency verification: verifies sales_models runs in pure Python without scikit-learn.
"""

import unittest
import os
import sys
import tempfile
import shutil
from unittest.mock import patch, MagicMock

from fastapi import HTTPException
from fastapi.testclient import TestClient

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from main import (
    app,
    is_production,
    get_expected_api_key,
    verify_api_key,
    get_server_config,
    resolve_uvicorn_startup,
    run_server,
    startup_event,
)
import init_db


class TestPhase8B2DependencyAndStartup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.test_db_path = os.path.join(self.test_dir, "test_sec_8b2.db")
        init_db.init_db(self.test_db_path)

        self.env_patcher = patch.dict(os.environ, {
            "DATABASE_PATH": self.test_db_path,
        }, clear=False)
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # =========================================================================
    # 1. DETERMINISTIC PRECEDENCE & IDENTICAL KEY RESOLUTION
    # =========================================================================

    def test_key_precedence_chain_and_whitespace_immunity(self):
        """
        Verify deterministic precedence: BACKEND_API_KEY -> API_KEY -> INTELLIOPS_API_KEY.
        Verify whitespace-only entries in higher-precedence vars do not shadow lower-precedence vars.
        """
        key1 = "backend_key_1111111111"
        key2 = "api_key_22222222222222"
        key3 = "intelliops_key_3333333333"

        # Case 1: All three set -> BACKEND_API_KEY wins
        with patch.dict(os.environ, {"BACKEND_API_KEY": key1, "API_KEY": key2, "INTELLIOPS_API_KEY": key3}, clear=True):
            self.assertEqual(get_expected_api_key(), key1)

        # Case 2: BACKEND_API_KEY unset -> API_KEY wins
        with patch.dict(os.environ, {"BACKEND_API_KEY": "", "API_KEY": key2, "INTELLIOPS_API_KEY": key3}, clear=True):
            self.assertEqual(get_expected_api_key(), key2)

        # Case 3: BACKEND_API_KEY whitespace only -> falls back to API_KEY
        with patch.dict(os.environ, {"BACKEND_API_KEY": "   ", "API_KEY": key2, "INTELLIOPS_API_KEY": key3}, clear=True):
            self.assertEqual(get_expected_api_key(), key2)

        # Case 4: BACKEND_API_KEY & API_KEY whitespace only -> falls back to INTELLIOPS_API_KEY
        with patch.dict(os.environ, {"BACKEND_API_KEY": "  ", "API_KEY": "   ", "INTELLIOPS_API_KEY": key3}, clear=True):
            self.assertEqual(get_expected_api_key(), key3)

        # Case 5: All unset or whitespace -> None
        with patch.dict(os.environ, {"BACKEND_API_KEY": "", "API_KEY": " ", "INTELLIOPS_API_KEY": ""}, clear=True):
            self.assertIsNone(get_expected_api_key())

    def test_startup_and_request_auth_use_exact_same_resolved_key(self):
        """
        Startup validation and verify_api_key MUST resolve the exact same key.
        Conflicting key variables cannot cause startup to validate one key while requests check another.
        """
        key1 = "backend_active_key_123456"
        key2 = "shadowed_api_key_654321"

        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "BACKEND_API_KEY": key1,
            "API_KEY": key2,
            "DATABASE_PATH": self.test_db_path,
        }, clear=True):
            # Startup validates key1
            import asyncio
            asyncio.run(startup_event())

            # verify_api_key accepts key1 and strictly rejects key2
            self.assertTrue(verify_api_key(key1))
            with self.assertRaises(HTTPException) as ctx:
                verify_api_key(key2)
            self.assertEqual(ctx.exception.status_code, 401)

    def test_weak_effective_key_fails_closed_in_production(self):
        """Weak resolved key (< 16 chars) fails closed at startup AND in verify_api_key."""
        weak_key = "short_key"
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "BACKEND_API_KEY": weak_key,
        }, clear=True):
            import asyncio
            # Startup raises RuntimeError
            with self.assertRaises(RuntimeError) as ctx_start:
                asyncio.run(startup_event())
            self.assertIn("at least 16 characters", str(ctx_start.exception))

            # verify_api_key raises HTTP 500
            with self.assertRaises(HTTPException) as ctx_req:
                verify_api_key(weak_key)
            self.assertEqual(ctx_req.exception.status_code, 500)
            self.assertIn("at least 16 characters", ctx_req.exception.detail)

    def test_secret_values_never_disclosed_in_error_payloads(self):
        """Error details in 401, 403, and 500 responses must never leak secret values."""
        secret = "ultra_secret_production_key_99999"
        with patch.dict(os.environ, {"APP_ENV": "production", "BACKEND_API_KEY": secret}, clear=True):
            # 401 on missing key
            with self.assertRaises(HTTPException) as ctx401_miss:
                verify_api_key(None)
            self.assertNotIn(secret, ctx401_miss.exception.detail)

            # 401 on wrong key
            with self.assertRaises(HTTPException) as ctx401_wrong:
                verify_api_key("attacker_guess")
            self.assertNotIn(secret, ctx401_wrong.exception.detail)
            self.assertNotIn("attacker_guess", ctx401_wrong.exception.detail)

        # 500 on weak key
        weak = "weak_12345"
        with patch.dict(os.environ, {"APP_ENV": "production", "BACKEND_API_KEY": weak}, clear=True):
            with self.assertRaises(HTTPException) as ctx500:
                verify_api_key("client_attempt")
            self.assertNotIn(weak, ctx500.exception.detail)

    # =========================================================================
    # 2. CONFLICTING ENVIRONMENT VARIABLES (FAIL-SECURE RESOLUTION)
    # =========================================================================

    def test_conflicting_app_env_and_environment_fails_secure(self):
        """If either APP_ENV or ENVIRONMENT indicates production or staging, production rules apply."""
        test_pairs = [
            ("development", "production", True),
            ("production", "development", True),
            ("development", "staging", True),
            ("staging", "development", True),
            ("dev", "prod", True),
            ("prod", "dev", True),
            ("development", "development", False),
            ("test", "local", False),
        ]
        for app_val, env_val, expected_is_prod in test_pairs:
            with patch.dict(os.environ, {"APP_ENV": app_val, "ENVIRONMENT": env_val}, clear=True):
                self.assertEqual(
                    is_production(),
                    expected_is_prod,
                    f"Failed for APP_ENV={app_val}, ENVIRONMENT={env_val}"
                )

    def test_debug_and_reload_cannot_override_production_security(self):
        """DEBUG=true or RELOAD=true cannot disable production mode or enable reload in production."""
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "DEBUG": "true",
            "RELOAD": "true",
        }, clear=True):
            self.assertTrue(is_production())
            cfg = get_server_config()
            self.assertFalse(cfg["reload"])

    # =========================================================================
    # 3. DIRECT UVICORN INVOCATION INTERCEPTION & RUN_SERVER TESTING
    # =========================================================================

    @patch("uvicorn.run")
    def test_uvicorn_run_interception_production_forces_reload_false(self, mock_uvicorn_run):
        """
        Directly intercept uvicorn.run to verify that running with --prod or in production
        strictly passes reload=False to Uvicorn, even when --reload CLI flag is passed.
        """
        with patch.dict(os.environ, {"APP_ENV": "production"}, clear=True):
            run_server(["--reload", "--port", "8005", "--host", "127.0.0.1"])
            mock_uvicorn_run.assert_called_once()
            kwargs = mock_uvicorn_run.call_args[1]
            self.assertEqual(kwargs["app"], "main:app")
            self.assertEqual(kwargs["host"], "127.0.0.1")
            self.assertEqual(kwargs["port"], 8005)
            self.assertFalse(kwargs["reload"])

    @patch("uvicorn.run")
    def test_uvicorn_run_interception_cli_prod_flag_enforces_production(self, mock_uvicorn_run):
        """Passing --prod on the CLI sets production mode and disables reload."""
        with patch.dict(os.environ, {"APP_ENV": "development"}, clear=True):
            run_server(["--prod", "--reload"])
            mock_uvicorn_run.assert_called_once()
            kwargs = mock_uvicorn_run.call_args[1]
            self.assertTrue(is_production())
            self.assertFalse(kwargs["reload"])

    @patch("uvicorn.run")
    def test_uvicorn_run_interception_development_permits_reload(self, mock_uvicorn_run):
        """In development mode, passing --reload correctly enables reload on uvicorn.run."""
        with patch.dict(os.environ, {"APP_ENV": "development"}, clear=True):
            run_server(["--reload", "--port", "8000"])
            mock_uvicorn_run.assert_called_once()
            kwargs = mock_uvicorn_run.call_args[1]
            self.assertTrue(kwargs["reload"])
            self.assertEqual(kwargs["port"], 8000)

    @patch("uvicorn.run")
    def test_uvicorn_run_interception_env_host_and_port_respected(self, mock_uvicorn_run):
        """Environment variables HOST and PORT are respected when CLI flags are omitted."""
        custom_env = {
            "APP_ENV": "development",
            "HOST": "0.0.0.0",
            "PORT": "8888",
        }
        with patch.dict(os.environ, custom_env, clear=True):
            run_server([])
            mock_uvicorn_run.assert_called_once()
            kwargs = mock_uvicorn_run.call_args[1]
            self.assertEqual(kwargs["host"], "0.0.0.0")
            self.assertEqual(kwargs["port"], 8888)
            self.assertFalse(kwargs["reload"])

    # =========================================================================
    # 4. DEPENDENCY MANIFEST & PURE-PYTHON ARCHITECTURE AUDIT
    # =========================================================================

    def test_requirements_txt_contains_required_dependencies(self):
        """backend/requirements.txt must explicitly include python-multipart, pytest, sqlglot."""
        req_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "requirements.txt"))
        self.assertTrue(os.path.isfile(req_path), "backend/requirements.txt not found")
        with open(req_path, "r", encoding="utf-8") as f:
            lines = [line.strip().lower() for line in f if line.strip() and not line.startswith("#")]

        self.assertIn("python-multipart", lines, "python-multipart missing from requirements.txt")
        self.assertIn("pytest", lines, "pytest missing from requirements.txt")
        self.assertIn("sqlglot", lines, "sqlglot missing from requirements.txt")
        self.assertIn("fastapi", lines, "fastapi missing from requirements.txt")

    def test_sales_models_are_pure_python_without_sklearn(self):
        """Verify sales forecasting model architectures run purely in Python with zero sklearn dependency."""
        import ml.sales_models as sm
        import inspect

        source = inspect.getsource(sm)
        self.assertNotIn("import sklearn", source)
        self.assertNotIn("from sklearn", source)

        # Verify DecisionTreeRegressorModel executes fit and predict in pure Python
        dt = sm.DecisionTreeRegressorModel(max_depth=3, min_samples_split=2)
        X = [[1.0, 2.0], [2.0, 3.0], [3.0, 4.0], [4.0, 5.0]]
        y = [10.0, 20.0, 30.0, 40.0]
        dt.fit(X, y)
        preds = dt.predict([[2.5, 3.5]])
        self.assertEqual(len(preds), 1)
        self.assertIsInstance(preds[0], float)


if __name__ == "__main__":
    unittest.main()
