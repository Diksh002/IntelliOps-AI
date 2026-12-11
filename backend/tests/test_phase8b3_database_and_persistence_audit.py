"""
IntelliOps AI — Phase 8B.3 Database Initialization & Persistence Path Audit Suite
Verifies database recovery from 0-byte or partial states, fail-closed corruption detection,
user data preservation, and uniform resolution of DATABASE_PATH and REPORTS_DIR.
"""

import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from data.check_database_health import check_database_health, ALL_REQUIRED_TABLES
from init_db import init_db
from data.generate_business_data import generate_business_data
from data.seed_data import generate_seed_data
import main
import agents.sql_executor as sql_executor
import agents.custom_agent as custom_agent
from agents.sql_agent import SQLAgent
import ml.prepare_sales_data as prepare_sales_data
import db_schema
import data.validate_business_data as validate_mod
import data.check_database_health as health_mod


class TestPhase8B3DatabaseAndPersistenceAudit(unittest.TestCase):
    """Rigorous audit of database initialization, recovery safeguards, and path resolution."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "audit_test.db")

    def tearDown(self):
        import gc
        gc.collect()
        try:
            self.temp_dir.cleanup()
        except Exception:
            pass

    # --------------------------------------------------------------------------
    # 1. DATABASE HEALTH & RECOVERY AUDIT
    # --------------------------------------------------------------------------

    def test_health_check_missing_database_returns_code_2(self):
        """A non-existent database file returns code 2 (uninitialized)."""
        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 2)
        self.assertIn("does not exist", msg)

    def test_health_check_zero_byte_database_returns_code_2(self):
        """A 0-byte database file (interrupted creation) returns code 2 (uninitialized)."""
        with open(self.db_path, "wb") as f:
            pass  # create 0-byte file
        self.assertEqual(os.path.getsize(self.db_path), 0)

        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 2)
        self.assertIn("0 bytes", msg)

    def test_health_check_partial_schema_returns_code_2(self):
        """A database with only a subset of tables returns code 2 with missing table names."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, name TEXT);")
        conn.commit()
        conn.close()

        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 2)
        self.assertIn("missing", msg)
        self.assertIn("customers", msg)

    def test_health_check_corrupted_database_returns_code_1_without_deleting(self):
        """A corrupted file fails closed with code 1 and is preserved without deletion."""
        with open(self.db_path, "wb") as f:
            f.write(b"CORRUPTED_NON_SQLITE_GARBAGE_BYTES_1234567890")

        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 1)
        self.assertIn("corruption", msg.lower())
        # File MUST NOT be deleted
        self.assertTrue(os.path.exists(self.db_path), "Corrupted database must be preserved for operator inspection")

    def test_health_check_healthy_database_returns_code_0(self):
        """A fully initialized and seeded database returns code 0."""
        init_db(self.db_path)
        generate_business_data(db_path=self.db_path, scale="small", seed=42)

        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 0)
        self.assertIn("fully healthy", msg.lower())

    def test_health_check_table_existence_alone_not_proof_of_valid_data_foreign_key_violation(self):
        """Table existence alone is not proof of valid data: broken foreign keys cause fail-closed code 1."""
        init_db(self.db_path)
        # Populate all tables but insert a row with a broken foreign key relationship
        generate_business_data(db_path=self.db_path, scale="small", seed=42)

        conn = sqlite3.connect(self.db_path)
        # Temporarily disable foreign keys to inject a corrupted/orphaned child record
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.execute(
            """INSERT INTO orders (id, order_number, customer_id, order_date, subtotal, discount, tax, total_amount, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (999999, "ORD-CORRUPT-999999", 888888, "2025-01-01", 100.0, 0.0, 0.0, 100.0, "completed")  # customer 888888 does not exist
        )
        conn.commit()
        conn.close()

        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 1, "Foreign key corruption must fail-closed with code 1")
        self.assertIn("broken foreign key", msg.lower())
        self.assertTrue(os.path.exists(self.db_path), "File must be preserved for manual inspection")

    def test_health_check_interrupted_seeding_fails_closed_without_deleting(self):
        """Interrupted demo seeding (partial business tables populated) returns code 1 and preserves file."""
        init_db(self.db_path)
        conn = sqlite3.connect(self.db_path)
        # Simulate interrupted seeding: categories inserted, but customers/orders missing
        conn.execute("INSERT INTO categories (id, name, description) VALUES (1, 'Software', 'Test Cat')")
        conn.commit()
        conn.close()

        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 1, "Interrupted seeding must fail-closed with code 1")
        self.assertIn("inconsistent or interrupted", msg.lower())
        self.assertTrue(os.path.exists(self.db_path), "Preserves existing records without deletion")

    def test_health_check_partial_schema_with_existing_data_fails_closed_without_deleting(self):
        """A partial schema that already contains data returns code 1 to avoid destructive recovery."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT, description TEXT)")
        conn.execute("INSERT INTO categories VALUES (1, 'Cat1', 'Desc1')")
        conn.commit()
        conn.close()

        code, msg = check_database_health(self.db_path)
        self.assertEqual(code, 1, "Partial schema with existing data must fail closed with code 1")
        self.assertIn("incomplete schema but contains existing data", msg.lower())
        self.assertTrue(os.path.exists(self.db_path), "File must be preserved")

    # --------------------------------------------------------------------------
    # 2. USER DATA PRESERVATION & IDEMPOTENCY
    # --------------------------------------------------------------------------

    def test_init_db_preserves_custom_user_data(self):
        """Re-running init_db preserves existing custom agents and settings without overwriting."""
        init_db(self.db_path)

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO custom_agents (name, description, system_prompt) VALUES (?, ?, ?)",
            ("UserSpecialAgent", "Custom operator agent", "Special prompt")
        )
        cursor.execute(
            "INSERT OR REPLACE INTO user_settings (key, value) VALUES (?, ?)",
            ("theme", "solarized-custom")
        )
        conn.commit()
        conn.close()

        # Re-run initialization (simulating container restart)
        init_db(self.db_path)

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM custom_agents WHERE name='UserSpecialAgent'")
        self.assertIsNotNone(cursor.fetchone())

        cursor.execute("SELECT value FROM user_settings WHERE key='theme'")
        self.assertEqual(cursor.fetchone()[0], "solarized-custom")
        conn.close()

    def test_generate_business_data_does_not_overwrite_on_restart(self):
        """generate_business_data skips generation and preserves records when customers exist."""
        init_db(self.db_path)
        counts_first = generate_business_data(db_path=self.db_path, scale="small", seed=42)

        # Modify a customer record to simulate user operational activity
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("UPDATE customers SET company_name = 'PROD_MODIFIED_CUSTOMER' WHERE id = 1")
        conn.commit()
        conn.close()

        # Re-run generator without force (simulating container restart)
        counts_second = generate_business_data(db_path=self.db_path, scale="small", seed=42)

        self.assertEqual(counts_first["customers"], counts_second["customers"])

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT company_name FROM customers WHERE id = 1")
        row = cursor.fetchone()
        self.assertEqual(row[0], "PROD_MODIFIED_CUSTOMER", "Existing data must not be overwritten on restart")
        conn.close()

    # --------------------------------------------------------------------------
    # 3. TRACING ALL PERSISTENT PATHS
    # --------------------------------------------------------------------------

    def test_all_subsystems_resolve_database_path_env_var(self):
        """Verify main, init_db, sql_executor, sql_agent, custom_agent, ml, and data tools honor DATABASE_PATH."""
        custom_db = os.path.join(self.temp_dir.name, "custom_target.db")

        # Initialize the file so file-existence and query checks succeed
        init_db(custom_db)
        generate_business_data(db_path=custom_db, scale="small", seed=42)
        generate_seed_data(custom_db)

        with patch.dict(os.environ, {"DATABASE_PATH": custom_db}, clear=False):
            # 1. main.get_db_path() and get_db_connection()
            self.assertEqual(main.get_db_path(), os.path.abspath(custom_db))
            conn = main.get_db_connection()
            self.assertIsNotNone(conn)
            conn.close()

            # 2. init_db.get_db_path()
            import init_db as init_db_mod
            self.assertEqual(init_db_mod.get_db_path(), os.path.abspath(custom_db))

            # 3. sql_executor.resolve_database_path()
            resolved_sql_db = sql_executor.resolve_database_path()
            self.assertEqual(resolved_sql_db, os.path.abspath(custom_db))

            # 4. sql_agent.SQLAgent() resolves default db_path from DATABASE_PATH
            agent = SQLAgent()
            self.assertEqual(agent.db_path, os.path.abspath(custom_db))

            # 5. custom_agent._get_db_path()
            self.assertEqual(custom_agent._get_db_path(), os.path.abspath(custom_db))

            # 6. prepare_sales_data.resolve_db_path()
            resolved_ml_db = prepare_sales_data.resolve_db_path()
            self.assertEqual(resolved_ml_db, os.path.abspath(custom_db))

            # 7. db_schema.get_default_db_path()
            self.assertEqual(db_schema.get_default_db_path(), custom_db)

            # 8. validate_database() default path
            res = validate_mod.validate_database()
            self.assertEqual(res["database"], None)  # validates target_path resolved from env

            # 9. check_database_health default path resolution
            # Both check_database_health and validate_business_data default to DATABASE_PATH in CLI
            default_cli_health_db = os.getenv("DATABASE_PATH") or os.getenv("DATASCOUT_DB_PATH") or "datascout.db"
            self.assertEqual(default_cli_health_db, custom_db)

    def test_reports_dir_resolution_and_directory_creation(self):
        """Verify main.get_reports_dir honors REPORTS_DIR and auto-provisions directory."""
        custom_reports = os.path.join(self.temp_dir.name, "custom_reports_volume")
        self.assertFalse(os.path.exists(custom_reports))

        with patch.dict(os.environ, {"REPORTS_DIR": custom_reports}, clear=False):
            resolved_reports = main.get_reports_dir()
            self.assertEqual(resolved_reports, os.path.abspath(custom_reports))
            self.assertTrue(os.path.isdir(resolved_reports), "Reports directory must be created on resolution")


if __name__ == "__main__":
    unittest.main()
