"""
IntelliOps AI — Database Health & Integrity Checker
Verifies SQLite database existence, schema completeness, and physical integrity
without mutating or deleting persistent files.

Exit Codes:
  0: Database is healthy (all required enterprise and business tables exist, integrity check OK).
  2: Database is missing, uninitialized, or partially initialized (missing required tables).
  1: Database is corrupted, locked, or physically unreadable (operator recovery required).
"""

import os
import sys
import sqlite3
import argparse
import logging
from typing import Set, Tuple

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# Mandatory tables required for operational integrity
REQUIRED_ENTERPRISE_TABLES = {
    "documents",
    "agent_logs",
    "query_audit",
    "custom_agents",
    "user_settings",
}

REQUIRED_BUSINESS_TABLES = {
    "categories",
    "products",
    "customers",
    "marketing_campaigns",
    "orders",
    "order_items",
    "payments",
    "inventory",
    "customer_interactions",
    "support_tickets",
}

ALL_REQUIRED_TABLES = REQUIRED_ENTERPRISE_TABLES | REQUIRED_BUSINESS_TABLES


def check_database_health(db_path: str) -> Tuple[int, str]:
    """
    Inspects database file existence, integrity, and schema completeness.

    Returns:
        (exit_code, description_message)
    """
    if not os.path.exists(db_path):
        return 2, f"Database file does not exist at '{db_path}'."

    if os.path.getsize(db_path) == 0:
        return 2, f"Database file at '{db_path}' exists but has 0 bytes (uninitialized)."

    # Attempt connection and read-only integrity check
    conn = None
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True, timeout=30.0)
        conn.execute("PRAGMA busy_timeout = 30000;")
        cursor = conn.cursor()

        # 1. Physical SQLite quick_check
        cursor.execute("PRAGMA quick_check;")
        check_result = cursor.fetchone()
        if not check_result or check_result[0].lower() != "ok":
            return 1, f"Database physical integrity check failed: {check_result}"

        # 2. Schema inspection
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
        existing_tables: Set[str] = {row[0] for row in cursor.fetchall()}

        missing_tables = ALL_REQUIRED_TABLES - existing_tables
        if missing_tables:
            # Check if any existing business table contains data
            existing_biz_tables = existing_tables & REQUIRED_BUSINESS_TABLES
            has_existing_biz_data = False
            for tbl in existing_biz_tables:
                cursor.execute(f"SELECT COUNT(*) FROM {tbl};")
                if cursor.fetchone()[0] > 0:
                    has_existing_biz_data = True
                    break

            if has_existing_biz_data:
                return 1, (
                    f"Database has incomplete schema but contains existing data (missing {len(missing_tables)} tables: "
                    f"{sorted(missing_tables)}). Failing closed to prevent data loss. Manual operator recovery required."
                )

            return 2, f"Database exists but is missing {len(missing_tables)} required tables: {sorted(missing_tables)}."

        # 3. Referential integrity check
        cursor.execute("PRAGMA foreign_key_check;")
        fk_violations = cursor.fetchall()
        if fk_violations:
            return 1, f"Database has {len(fk_violations)} broken foreign key relationships. Fail-closed to protect data integrity."

        # 4. Data population and consistency check across business tables
        biz_counts = {}
        for tbl in sorted(REQUIRED_BUSINESS_TABLES):
            cursor.execute(f"SELECT COUNT(*) FROM {tbl};")
            biz_counts[tbl] = cursor.fetchone()[0]

        empty_biz_tables = [tbl for tbl, count in biz_counts.items() if count == 0]
        populated_biz_tables = [tbl for tbl, count in biz_counts.items() if count > 0]

        # Case A: All business tables are empty
        if not populated_biz_tables:
            # Check if operational enterprise tables have user records
            doc_count = 0
            agent_count = 0
            if "documents" in existing_tables:
                cursor.execute("SELECT COUNT(*) FROM documents;")
                doc_count = cursor.fetchone()[0]
            if "custom_agents" in existing_tables:
                cursor.execute("SELECT COUNT(*) FROM custom_agents;")
                agent_count = cursor.fetchone()[0]

            if doc_count > 0 or agent_count > 0:
                return 0, f"Database is healthy operational store ({len(existing_tables)} tables present, {doc_count} documents, {agent_count} custom agents)."

            return 2, "Database schema exists but business tables are unpopulated (needs demo data seeding)."

        # Case B: All business tables are populated
        if not empty_biz_tables:
            customer_count = biz_counts.get("customers", 0)
            return 0, f"Database is fully healthy ({len(existing_tables)} tables present, {customer_count} customers, foreign key integrity verified)."

        # Case C: Partial or interrupted seeding (some business tables populated, some empty)
        return 1, (
            f"Database has inconsistent or interrupted business data ({len(populated_biz_tables)} populated tables, "
            f"but {len(empty_biz_tables)} empty: {sorted(empty_biz_tables)}). Failing closed to prevent destructive overwrite. "
            f"Manual operator recovery required."
        )

    except sqlite3.DatabaseError as db_err:
        return 1, f"Database corruption or SQLite error: {db_err}"
    except Exception as e:
        return 1, f"Unexpected error checking database health: {e}"
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


if __name__ == "__main__":
    default_db = os.getenv("DATABASE_PATH") or os.getenv("DATASCOUT_DB_PATH") or "datascout.db"
    parser = argparse.ArgumentParser(description="Check IntelliOps AI SQLite database health and integrity")
    parser.add_argument("--db", type=str, default=default_db, help="Target SQLite database file")
    args = parser.parse_args()

    code, msg = check_database_health(args.db)
    if code == 0:
        logger.info(f"[HEALTH OK] {msg}")
    elif code == 2:
        logger.warning(f"[NEEDS INIT] {msg}")
    else:
        logger.error(f"[CORRUPTED/ERROR] {msg}")

    sys.exit(code)
