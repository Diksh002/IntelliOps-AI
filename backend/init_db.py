import sqlite3
import os

from typing import Optional

def get_db_path() -> str:
    db_env = os.getenv("DATABASE_PATH") or os.getenv("DATASCOUT_DB_PATH") or os.getenv("SQLITE_DB_PATH")
    if db_env:
        return os.path.abspath(db_env)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(base_dir, "datascout.db")
    if os.path.isfile(candidate):
        return candidate
    return os.path.abspath("datascout.db")

def init_db(db_path: Optional[str] = None):
    target_path = db_path or get_db_path()
    print(f"Initializing Enterprise Database Schema in: {target_path}")
    conn = sqlite3.connect(target_path, timeout=30.0)
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        cursor = conn.cursor()

        # Documents Table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                size TEXT,
                upload_date TEXT,
                status TEXT DEFAULT 'pending',
                entities_count INTEGER DEFAULT 0,
                storage_path TEXT,
                processing_started_at TEXT,
                processing_completed_at TEXT,
                error_message TEXT
            )
        """)
        for col_def in (
            "ALTER TABLE documents ADD COLUMN storage_path TEXT",
            "ALTER TABLE documents ADD COLUMN processing_started_at TEXT",
            "ALTER TABLE documents ADD COLUMN processing_completed_at TEXT",
            "ALTER TABLE documents ADD COLUMN error_message TEXT",
        ):
            try:
                cursor.execute(col_def)
            except sqlite3.OperationalError:
                pass

        # Agent Activity Logs
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT,
                query TEXT,
                status TEXT,
                timestamp TEXT,
                duration_ms INTEGER
            )
        """)

        # Ensure query_audit exists (created by SQL agent, but good to ensure)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS query_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                query TEXT,
                result TEXT
            )
        """)

        # Custom Agents
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS custom_agents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                system_prompt TEXT,
                tools TEXT DEFAULT '[]',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Migration: add tools column if custom_agents was created by older schema
        try:
            cursor.execute("ALTER TABLE custom_agents ADD COLUMN tools TEXT DEFAULT '[]'")
        except sqlite3.OperationalError:
            pass

        # User Settings
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Insert default settings if not exists
        cursor.execute("""
            INSERT OR IGNORE INTO user_settings (key, value) VALUES
            ('openai_model', 'gpt-4o'),
            ('theme', 'dark'),
            ('notifications', 'true'),
            ('auto_save', 'true')
        """)

        conn.commit()
    finally:
        conn.close()
    print("[OK] Database initialized with Enterprise tables.")

    # Initialize relational business schema
    from db_schema import init_relational_schema
    init_relational_schema(target_path)

if __name__ == "__main__":
    init_db()
