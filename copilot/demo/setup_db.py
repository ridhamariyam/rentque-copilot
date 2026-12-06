"""Build a LOCAL demo or test database: Rentque schema subset + copilot views + read-only role.

    python -m copilot.demo.setup_db --target demo   # uses DEMO_ADMIN_DATABASE_URL
    python -m copilot.demo.setup_db --target test   # uses TEST_ADMIN_DATABASE_URL

Destructive: it drops and recreates the `public` schema. `assert_local_database`
refuses anything that is not a local *_demo / *_test database.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_SQL = REPO_ROOT / "db" / "rentque_schema.sql"
VIEWS_SQL = REPO_ROOT / "db" / "copilot_views.sql"

RO_ROLE = "copilot_ro"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}


def assert_local_database(url: str) -> str:
    """Return the database name, or raise unless `url` is a local *_demo/*_test database.

    The guard that makes these destructive scripts impossible to aim at
    production by accident.
    """
    info = conninfo_to_dict(url)
    host = str(info.get("host", ""))
    dbname = str(info.get("dbname", ""))
    if host not in _LOCAL_HOSTS:
        raise SystemExit(f"Refusing: host {host!r} is not local.")
    if not (dbname.endswith("_demo") or dbname.endswith("_test")):
        raise SystemExit(f"Refusing: database {dbname!r} does not end in _demo or _test.")
    return dbname


def ensure_readonly_role(conn: psycopg.Connection, password: str) -> None:
    """Create/refresh `copilot_ro`: login, read-only by default, no access to `public` tables."""
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (RO_ROLE,)).fetchone()
    verb = sql.SQL("ALTER") if exists else sql.SQL("CREATE")
    conn.execute(
        sql.SQL("{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
            verb, sql.Identifier(RO_ROLE), sql.Literal(password)
        )
    )
    for setting in ("default_transaction_read_only = on", "statement_timeout = '5s'"):
        # The timeout makes a pathological query fail fast as a tool error
        # instead of hanging a chat (see docs/decisions.md D6).
        conn.execute(sql.SQL("ALTER ROLE {} SET " + setting).format(sql.Identifier(RO_ROLE)))


def grant_readonly(conn: psycopg.Connection, dbname: str) -> None:
    role = sql.Identifier(RO_ROLE)
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(dbname), role))
    conn.execute(sql.SQL("REVOKE ALL ON SCHEMA public FROM {}").format(role))
    conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(role))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA copilot TO {}").format(role))
    conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA copilot TO {}").format(role))
    conn.execute(sql.SQL("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA copilot TO {}").format(role))
    # Postgres < 15 lets every role create objects in `public`; close that.
    conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")


def setup_database(admin_url: str, ro_password: str) -> None:
    """(Re)create the schema, views and grants. Idempotent; wipes all data."""
    dbname = assert_local_database(admin_url)
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS copilot CASCADE")
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute("CREATE SCHEMA copilot")
        conn.execute(SCHEMA_SQL.read_text())
        conn.execute(VIEWS_SQL.read_text())
        ensure_readonly_role(conn, ro_password)
        grant_readonly(conn, dbname)


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=["demo", "test"], required=True)
    args = parser.parse_args()
    url = os.environ[f"{args.target.upper()}_ADMIN_DATABASE_URL"]
    setup_database(url, os.environ["COPILOT_RO_PASSWORD"])
    print(f"Set up {assert_local_database(url)}: schema, copilot views, role {RO_ROLE}.")


if __name__ == "__main__":
    main()
