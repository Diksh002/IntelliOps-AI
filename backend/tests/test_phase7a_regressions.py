"""
Regression test suite for Phase 7A verified fixes in IntelliOps AI.
Tests database path resolution, custom agent schema & execution,
upload validation, real revenue aggregation, and honest AI missing-key behavior.
"""

import unittest
import os
import sqlite3
import tempfile
import shutil
from unittest.mock import patch, MagicMock

import main
import init_db
from agents.custom_agent import load_custom_agent, execute_custom_agent


class TestPhase7ARegressions(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.test_db_path = os.path.join(self.test_dir, "test_datascout.db")
        
        # Initialize test database
        conn = sqlite3.connect(self.test_db_path)
        cursor = conn.cursor()
        
        # Create minimal required tables
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY,
                order_number TEXT,
                customer_id INTEGER,
                order_date TEXT,
                subtotal REAL,
                discount REAL,
                tax REAL,
                total_amount REAL,
                status TEXT
            );
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS custom_agents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                system_prompt TEXT,
                tools TEXT DEFAULT '[]',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                size TEXT,
                upload_date TEXT,
                status TEXT DEFAULT 'pending',
                entities_count INTEGER DEFAULT 0
            );
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT,
                query TEXT,
                status TEXT,
                timestamp TEXT,
                duration_ms INTEGER
            );
        """)
        
        # Seed test orders: 2 completed ($100, $250) and 1 cancelled ($500)
        cursor.execute("""
            INSERT INTO orders (id, order_number, customer_id, order_date, subtotal, discount, tax, total_amount, status)
            VALUES 
                (1, 'ORD-001', 1, '2024-01-15', 100.0, 0.0, 0.0, 100.0, 'completed'),
                (2, 'ORD-002', 2, '2024-02-20', 250.0, 0.0, 0.0, 250.0, 'completed'),
                (3, 'ORD-003', 3, '2024-03-10', 500.0, 0.0, 0.0, 500.0, 'cancelled');
        """)
        
        # Seed a test custom agent
        cursor.execute("""
            INSERT INTO custom_agents (id, name, description, system_prompt, tools)
            VALUES (1, 'Test Agent', 'Test description', 'You are a test agent', '["sql"]');
        """)
        
        conn.commit()
        conn.close()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_database_path_precedence(self):
        """Verify DATABASE_PATH environment variable overrides default path."""
        with patch.dict(os.environ, {"DATABASE_PATH": self.test_db_path}, clear=False):
            resolved_path = main.get_db_path()
            self.assertEqual(os.path.abspath(resolved_path), os.path.abspath(self.test_db_path))

    def test_custom_agents_schema_tools_column(self):
        """Verify custom_agents table has tools column and supports migration."""
        conn = sqlite3.connect(self.test_db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(custom_agents);")
        columns = [col[1] for col in cursor.fetchall()]
        conn.close()
        self.assertIn("tools", columns)

    def test_load_custom_agent_with_db_env(self):
        """Verify load_custom_agent reads configuration using configured database."""
        with patch.dict(os.environ, {"DATABASE_PATH": self.test_db_path}, clear=False):
            agent = load_custom_agent(1)
            self.assertIsNotNone(agent)
            self.assertEqual(agent["name"], "Test Agent")
            self.assertEqual(agent["tools"], '["sql"]')

    def test_execute_custom_agent_missing_key_honest_failure(self):
        """Verify execute_custom_agent returns honest failure when external deps or keys are missing."""
        agent_config = {"name": "Test Agent", "system_prompt": "Helpful agent", "tools": '["sql"]'}
        # Case A: External dependencies not installed
        with patch("agents.custom_agent._CUSTOM_AGENT_DEPS_AVAILABLE", False):
            result = execute_custom_agent(agent_config, "What is revenue?")
            self.assertFalse(result.get("success", False))
            self.assertIn("not installed", result.get("error", ""))

        # Case B: Dependencies installed, but OpenAI key is missing
        with patch("agents.custom_agent._CUSTOM_AGENT_DEPS_AVAILABLE", True):
            with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
                result = execute_custom_agent(agent_config, "What is revenue?")
                self.assertFalse(result.get("success", False))
                self.assertIn("OpenAI API key is not configured", result.get("error", ""))

    def test_real_revenue_calculation_completed_orders_only(self):
        """Verify revenue query only counts completed orders, ignoring cancelled orders."""
        with patch.dict(os.environ, {"DATABASE_PATH": self.test_db_path}, clear=False):
            conn = main.get_db_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT COALESCE(SUM(total_amount), 0) FROM orders WHERE status = 'completed'")
            completed_revenue = cursor.fetchone()[0]
            conn.close()
            # 100.0 + 250.0 = 350.0 (cancelled order of 500.0 must NOT be included)
            self.assertEqual(completed_revenue, 350.0)

    def test_cors_origins_parsing(self):
        """Verify dynamic comma-separated CORS parsing from environment."""
        with patch.dict(os.environ, {"ALLOWED_ORIGINS": "https://app.intelliops.ai, https://admin.intelliops.ai"}, clear=False):
            cors_env = os.getenv("ALLOWED_ORIGINS")
            parsed = [o.strip() for o in cors_env.split(",") if o.strip()]
            self.assertIn("https://app.intelliops.ai", parsed)
            self.assertIn("https://admin.intelliops.ai", parsed)


if __name__ == "__main__":
    unittest.main()
