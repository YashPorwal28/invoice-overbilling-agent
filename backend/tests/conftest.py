import os
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from overbilling import db
from overbilling.seed import seed
from overbilling.settings import Settings

URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://overbilling:overbilling@127.0.0.1:5541/overbilling_test"
)
# Tests never reach a paid API or the development database, whatever .env says.
os.environ["OPENAI_API_KEY"] = ""
os.environ["DATABASE_URL"] = URL
os.environ["DATABASE_RO_URL"] = make_conninfo(URL, user="overbilling_ro", password="overbilling_ro")


@pytest.fixture(scope="session")
def database_url() -> str:
    """A freshly seeded test database."""
    name = str(conninfo_to_dict(URL)["dbname"])
    if not name.endswith("_test"):
        pytest.fail(f"refusing to wipe {name!r}: the test database name must end in _test")
    try:
        with psycopg.connect(make_conninfo(URL, dbname="postgres"), autocommit=True) as conn:
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    except psycopg.OperationalError as error:
        pytest.fail(
            f"Postgres is not reachable ({error}). Run `docker compose up -d db`.", pytrace=False
        )
    with psycopg.connect(URL, autocommit=True) as conn:
        db.drop_schema(conn)
        db.apply_schema(conn)
        seed(conn, Settings().data_dir)
    return URL


@pytest.fixture
def conn(database_url: str) -> Iterator[psycopg.Connection]:
    """Changes made through this connection are rolled back."""
    with psycopg.connect(database_url) as connection:
        yield connection
        connection.rollback()
