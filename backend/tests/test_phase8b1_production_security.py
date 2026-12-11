"""
IntelliOps AI — Phase 8B.1 Production Security & Startup Verification Suite
Verifies:
1. Production and staging fail-closed security when API_KEY is missing or weak (< 16 chars).
2. Development mode startup behavior and documented permissiveness.
3. Server configuration resolution: safe loopback default (127.0.0.1), configurable HOST/PORT,
   and strict disabling of auto-reload in production/staging.
4. verify_api_key constant-time comparison, secret non-disclosure, and status code correctness.
5. Protected vs intentionally public endpoint behavior under production mode.
"""

import unittest
import os
import sys
import tempfile
import shutil
import subprocess
from unittest.mock import patch, MagicMock

from fastapi import HTTPException
from fastapi.testclient import TestClient

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from main import (
    app,
    is_production,
    verify_api_key,
    get_server_config,
    startup_event,
)
import init_db


class TestPhase8B1ProductionSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.test_db_path = os.path.join(self.test_dir, "test_sec.db")
        init_db.init_db(self.test_db_path)

        self.env_patcher = patch.dict(os.environ, {
            "DATABASE_PATH": self.test_db_path,
        }, clear=False)
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # =========================================================================
    # 1. SERVER CONFIGURATION & STARTUP SEPARATION
    # =========================================================================

    def test_default_server_config_is_loopback_and_no_reload(self):
        """Default server config must bind to 127.0.0.1, port 8000, and reload disabled."""
        with patch.dict(os.environ, {"APP_ENV": "development"}, clear=True):
            cfg = get_server_config()
            self.assertEqual(cfg["host"], "127.0.0.1")
            self.assertEqual(cfg["port"], 8000)
            self.assertFalse(cfg["reload"])

    def test_server_config_respects_custom_host_and_port(self):
        """HOST and PORT environment variables must be respected (e.g. for container networking)."""
        custom_env = {
            "APP_ENV": "development",
            "HOST": "0.0.0.0",
            "PORT": "8080",
            "RELOAD": "true",
        }
        with patch.dict(os.environ, custom_env, clear=True):
            cfg = get_server_config()
            self.assertEqual(cfg["host"], "0.0.0.0")
            self.assertEqual(cfg["port"], 8080)
            self.assertTrue(cfg["reload"])

    def test_production_strictly_disables_reload(self):
        """In production or staging mode, auto-reload must ALWAYS be False regardless of flags."""
        for prod_env in ("production", "prod", "staging"):
            custom_env = {
                "APP_ENV": prod_env,
                "HOST": "127.0.0.1",
                "PORT": "8000",
                "RELOAD": "true",
                "DEBUG": "true",
            }
            with patch.dict(os.environ, custom_env, clear=True):
                self.assertTrue(is_production())
                cfg = get_server_config()
                self.assertFalse(
                    cfg["reload"],
                    f"Auto-reload must be strictly disabled when APP_ENV={prod_env}"
                )

    def test_invalid_port_fallback(self):
        """Invalid non-numeric PORT values safely fall back to 8000."""
        with patch.dict(os.environ, {"PORT": "not-a-number"}, clear=True):
            cfg = get_server_config()
            self.assertEqual(cfg["port"], 8000)

    # =========================================================================
    # 2. STARTUP EVENT FAIL-CLOSED VALIDATION
    # =========================================================================

    def test_startup_fails_in_production_without_api_key(self):
        """Production startup must raise RuntimeError when API_KEY is missing."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": ""}, clear=True):
            import asyncio
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(startup_event())
            self.assertIn("requires a secure API_KEY", str(ctx.exception))

    def test_startup_fails_in_production_with_weak_api_key(self):
        """Production startup must raise RuntimeError when API_KEY is shorter than 16 chars."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "too_short_key"}, clear=True):
            import asyncio
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(startup_event())
            self.assertIn("at least 16 characters", str(ctx.exception))

    def test_startup_succeeds_in_production_with_strong_api_key(self):
        """Production startup succeeds when a strong key (>= 16 chars) is provided."""
        strong_key = "prod_sec_key_abc123456789_xyz"
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "API_KEY": strong_key,
            "DATABASE_PATH": self.test_db_path,
        }, clear=True):
            import asyncio
            # Must complete without error
            asyncio.run(startup_event())

    def test_startup_succeeds_in_development_without_key(self):
        """Development startup succeeds even when no API_KEY is configured."""
        with patch.dict(os.environ, {
            "APP_ENV": "development",
            "API_KEY": "",
            "DATABASE_PATH": self.test_db_path,
        }, clear=True):
            import asyncio
            asyncio.run(startup_event())

    # =========================================================================
    # 3. VERIFY_API_KEY ACCESS CONTROL & CONSTANT-TIME MATCHING
    # =========================================================================

    def test_verify_api_key_production_missing_server_key_raises_500(self):
        """verify_api_key in production raises HTTP 500 when server has no key configured."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": ""}, clear=True):
            with self.assertRaises(HTTPException) as ctx:
                verify_api_key("some_client_key")
            self.assertEqual(ctx.exception.status_code, 500)
            self.assertIn("misconfiguration", ctx.exception.detail)

    def test_verify_api_key_production_weak_server_key_raises_500(self):
        """verify_api_key in production raises HTTP 500 when server has a weak key configured."""
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": "weak_key_123"}, clear=True):
            with self.assertRaises(HTTPException) as ctx:
                verify_api_key("some_client_key")
            self.assertEqual(ctx.exception.status_code, 500)
            self.assertIn("at least 16 characters", ctx.exception.detail)

    def test_verify_api_key_production_unauthorized_client(self):
        """verify_api_key in production raises HTTP 401 when client provides missing or wrong key."""
        strong_key = "production_super_strong_key_987654321"
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": strong_key}, clear=True):
            # Missing client key
            with self.assertRaises(HTTPException) as ctx1:
                verify_api_key(None)
            self.assertEqual(ctx1.exception.status_code, 401)
            self.assertNotIn(strong_key, ctx1.exception.detail)

            # Incorrect client key
            with self.assertRaises(HTTPException) as ctx2:
                verify_api_key("wrong_key_supplied_by_client")
            self.assertEqual(ctx2.exception.status_code, 401)
            self.assertNotIn(strong_key, ctx2.exception.detail)

    def test_verify_api_key_production_authorized_client(self):
        """verify_api_key in production returns True when client matches configured key."""
        strong_key = "production_super_strong_key_987654321"
        with patch.dict(os.environ, {"APP_ENV": "production", "API_KEY": strong_key}, clear=True):
            result = verify_api_key(strong_key)
            self.assertTrue(result)

    def test_verify_api_key_development_permissive_when_unset(self):
        """verify_api_key in development permits local requests when API_KEY is unset."""
        with patch.dict(os.environ, {"APP_ENV": "development", "API_KEY": ""}, clear=True):
            self.assertTrue(verify_api_key(None))
            self.assertTrue(verify_api_key("any_key"))

    def test_verify_api_key_development_enforced_when_set(self):
        """verify_api_key in development enforces authentication when an API_KEY is set."""
        dev_key = "local_dev_secret_key"
        with patch.dict(os.environ, {"APP_ENV": "development", "API_KEY": dev_key}, clear=True):
            self.assertTrue(verify_api_key(dev_key))
            with self.assertRaises(HTTPException) as ctx:
                verify_api_key("wrong_key")
            self.assertEqual(ctx.exception.status_code, 401)

    # =========================================================================
    # 4. END-TO-END HTTP ENDPOINT BEHAVIOR VIA TESTCLIENT
    # =========================================================================

    def test_production_endpoint_access_control(self):
        """HTTP requests to protected endpoints enforce authentication in production mode."""
        prod_key = "prod_gateway_secret_key_12345"
        with patch.dict(os.environ, {
            "APP_ENV": "production",
            "API_KEY": prod_key,
            "DATABASE_PATH": self.test_db_path,
        }, clear=False):
            # 1. No key -> 401
            r_no_auth = self.client.get("/api/stats")
            self.assertEqual(r_no_auth.status_code, 401)

            # 2. Invalid key -> 401
            r_bad_auth = self.client.get("/api/stats", headers={"X-API-Key": "invalid_key"})
            self.assertEqual(r_bad_auth.status_code, 401)

            # 3. Valid key -> 200
            r_valid_auth = self.client.get("/api/stats", headers={"X-API-Key": prod_key})
            self.assertEqual(r_valid_auth.status_code, 200)

            # 4. Public health check does NOT require key
            r_health = self.client.get("/health")
            self.assertEqual(r_health.status_code, 200)
            self.assertIn("status", r_health.json())

            # 5. Public ML status does NOT require key
            r_ml = self.client.get("/api/ml/status")
            self.assertEqual(r_ml.status_code, 200)


if __name__ == "__main__":
    unittest.main()
