"""
Script to create the facegate_ai database in PostgreSQL if it does not exist.
Reads host, port, user, password, and database name from backend/.env via Settings.
"""
import sys
from pathlib import Path
import psycopg2
from psycopg2 import sql
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

backend_path = Path(__file__).resolve().parent.parent / "backend"
if str(backend_path) not in sys.path:
    sys.path.insert(0, str(backend_path))

from app.core.config import settings


def setup_db():
    conn = psycopg2.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        dbname="postgres",
    )
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    cur = conn.cursor()

    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (settings.DB_NAME,))
    if not cur.fetchone():
        cur.execute(
            sql.SQL("CREATE DATABASE {} ENCODING 'UTF8'").format(
                sql.Identifier(settings.DB_NAME)
            )
        )
        print(f"Database '{settings.DB_NAME}' created successfully on {settings.DB_HOST}:{settings.DB_PORT}.")
    else:
        print(f"Database '{settings.DB_NAME}' already exists on {settings.DB_HOST}:{settings.DB_PORT}.")

    cur.close()
    conn.close()


if __name__ == "__main__":
    setup_db()
