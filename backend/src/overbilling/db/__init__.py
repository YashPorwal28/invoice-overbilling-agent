from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import ConnectionPool

SCHEMA = Path(__file__).with_name("schema.sql")


def apply_schema(conn: psycopg.Connection) -> None:
    """Creates the tables on an empty database and does nothing otherwise."""
    with conn.transaction():
        # The API and the seed command can start at the same moment.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('overbilling.schema'))")
        if conn.execute("SELECT to_regclass('public.suppliers')").fetchone() == (None,):
            conn.execute(SCHEMA.read_bytes())


def open_pool(url: str) -> ConnectionPool:
    with psycopg.connect(url) as conn:
        apply_schema(conn)
    return ConnectionPool(url, open=True)


def drop_schema(conn: psycopg.Connection) -> None:
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")
    # A recreated schema loses the default grant the read-only role relies on.
    conn.execute("GRANT USAGE ON SCHEMA public TO PUBLIC")


def reset(url: str) -> None:
    target = conninfo_to_dict(url)
    if str(target.get("port")) != "5541" and target.get("host") != "db":
        raise ValueError("reset only runs against this project's database (port 5541 or host db)")
    with psycopg.connect(url) as conn:
        drop_schema(conn)
        apply_schema(conn)
