"""Start a persistent embedded PostgreSQL for local development.

This is a convenience for machines without Docker/PostgreSQL.  It is not used
in production.  It stores data in ``.pgdata/`` and leaves the server running
after the script exits (cleanup_mode=None).

Usage:
    pip install -e ".[dev,embedded-db]"
    python scripts/dev_postgres.py

Then run the app with the printed DATABASE_URL, or export it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

import asyncpg
from pgserver import get_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PGDATA = PROJECT_ROOT / ".pgdata"
SCHEMA_PATH = PROJECT_ROOT / "docs" / "schema.sql"

DB_USER = "autotg"
DB_PASSWORD = "autotg"
DB_NAME = "autotg"


async def main() -> None:
    srv = get_server(PGDATA, cleanup_mode=None)
    info = srv.get_postmaster_info()
    socket_dir = str(info.socket_dir)
    port = int(info.port)

    admin_conn = await asyncpg.connect(srv.get_uri())
    try:
        role_exists = await admin_conn.fetchval(
            "SELECT 1 FROM pg_roles WHERE rolname = $1",
            DB_USER,
        )
        if not role_exists:
            await admin_conn.execute(f"CREATE ROLE {DB_USER} LOGIN PASSWORD '{DB_PASSWORD}'")

        db_exists = await admin_conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            DB_NAME,
        )
        if not db_exists:
            await admin_conn.execute(f"CREATE DATABASE {DB_NAME} OWNER {DB_USER}")
    finally:
        await admin_conn.close()

    admin_db = await asyncpg.connect(srv.get_uri(database=DB_NAME))
    try:
        await admin_db.execute(f"GRANT ALL ON SCHEMA public TO {DB_USER}")
    finally:
        await admin_db.close()

    app_conn = await asyncpg.connect(
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        host=socket_dir,
        port=port,
    )
    try:
        schema_present = await app_conn.fetchval("SELECT to_regclass('public.users')")
        if schema_present is None:
            await app_conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            print("Applied docs/schema.sql")
        else:
            print("Schema already present; leaving it unchanged.")
    finally:
        await app_conn.close()

    socket_query = quote(socket_dir, safe="")
    database_url = f"postgresql+asyncpg://{DB_USER}:{DB_PASSWORD}@/{DB_NAME}?host={socket_query}"
    print()
    print("Embedded PostgreSQL is running.")
    print(f"PGDATA: {PGDATA}")
    print(f"Socket: {socket_dir}")
    print(f"Port:   {port}")
    print()
    print("Use this DATABASE_URL:")
    print(database_url)
    print()
    print("Example:")
    print(
        "DATABASE_URL='" + database_url + "' /tmp/autotg-venv/bin/python -m app.channel_tool"
    )


if __name__ == "__main__":
    asyncio.run(main())
