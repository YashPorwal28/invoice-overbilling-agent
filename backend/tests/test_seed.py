import psycopg
import pytest

from overbilling import db
from overbilling.seed import seed
from overbilling.settings import Settings


def test_seed_loads_the_dataset_and_no_ground_truth(conn: psycopg.Connection) -> None:
    counts = conn.execute(
        """
        SELECT (SELECT count(*) FROM suppliers),
               (SELECT count(DISTINCT document_id) FROM clauses),
               (SELECT count(*) FROM purchase_orders),
               (SELECT count(*) FROM invoices
                WHERE status = 'received' AND origin = 'dataset' AND extracted IS NULL),
               (SELECT count(*) FROM planted_errors)
        """
    ).fetchone()

    assert counts == (16, 41, 272, 180, 0)


def test_seeding_again_changes_nothing_until_the_embedding_model_does(
    conn: psycopg.Connection,
) -> None:
    again = seed(conn, Settings().data_dir)
    assert again["embedded"] == 0
    assert again["invoices"] == 180

    conn.execute("UPDATE clauses SET embedding_model = 'text-embedding-3-small'")
    switched = seed(conn, Settings().data_dir)
    assert switched["embedded"] == switched["clauses"] == again["clauses"]


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://someone@127.0.0.1:5432/overbilling",
        "postgresql://someone@localhost/overbilling",
    ],
)
def test_reset_refuses_any_other_database(url: str) -> None:
    with pytest.raises(ValueError, match="only runs against"):
        db.reset(url)
