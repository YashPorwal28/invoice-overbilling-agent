from datetime import date

import psycopg
import pytest

from overbilling.llm.embeddings import embed
from overbilling.retrieval import amendment_clauses, search_clauses


def ids(conn: psycopg.Connection, query: str, as_of: date, **kwargs: object) -> list[str]:
    hits = search_clauses(conn, supplier_id="SUP-01", query=query, as_of=as_of, **kwargs)  # type: ignore[arg-type]
    return [hit.clause.id for hit in hits]


def test_scripted_embeddings_are_repeatable_unit_vectors() -> None:
    first, again, other = embed(["fuel surcharge", "Fuel  surcharge!", "payment terms"])

    assert len(first) == 1536
    assert sum(value * value for value in first) == pytest.approx(1.0)
    assert first == again
    assert first != other


def test_a_sku_query_finds_both_the_base_rate_and_its_amendment(conn: psycopg.Connection) -> None:
    query = "Double-wall carton 430x310x250 PK-CTN-430"

    assert set(ids(conn, query, date(2025, 7, 1), k=2)) == {"CON-1001#2.1", "CON-1001-A1#1.1"}
    # The amendment starts on 1 June 2025.
    before = ids(conn, query, date(2025, 5, 31), k=20)
    assert before[0] == "CON-1001#2.1"
    assert not any(clause_id.startswith("CON-1001-A") for clause_id in before)


def test_a_question_matches_without_containing_every_word(conn: psycopg.Connection) -> None:
    found = ids(conn, "how much may they bill us for freight on one order", date(2025, 3, 1), k=3)

    assert "CON-1001#4.1" in found


def test_lapsed_returns_only_documents_that_had_ended(conn: psycopg.Connection) -> None:
    # CON-1001-A2 ran from 1 November 2025 to 31 January 2026.
    lapsed = ids(conn, "price", date(2026, 2, 1), k=50, lapsed=True)
    assert lapsed
    assert {clause_id.split("#")[0] for clause_id in lapsed} == {"CON-1001-A2"}

    assert ids(conn, "price", date(2026, 1, 31), lapsed=True) == []
    assert not any(i.startswith("CON-1001-A2#") for i in ids(conn, "price", date(2026, 2, 1), k=50))


def test_a_search_by_words_alone_calls_no_embedding_model(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(texts: list[str]) -> list[list[float]]:
        raise AssertionError("embedded")

    monkeypatch.setattr("overbilling.retrieval.embed", refuse)

    assert "CON-1001#2.1" in ids(conn, "PK-CTN-430", date(2025, 3, 1), vectors=False)


def test_search_stays_inside_the_supplier(conn: psycopg.Connection) -> None:
    hits = search_clauses(
        conn, supplier_id="SUP-02", query="PK-CTN-430 carton", as_of=date(2025, 7, 1), k=50
    )

    assert hits
    assert {hit.clause.supplier_id for hit in hits} == {"SUP-02"}


def test_amendment_clauses_are_those_in_force_on_the_date(conn: psycopg.Connection) -> None:
    def documents(as_of: date) -> set[str]:
        return {c.document_id for c in amendment_clauses(conn, "CON-1001", as_of)}

    assert documents(date(2025, 5, 31)) == set()
    assert documents(date(2025, 6, 1)) == {"CON-1001-A1"}
    assert {"CON-1001-A1", "CON-1001-A2"} <= documents(date(2026, 1, 31))
    assert "CON-1001-A2" not in documents(date(2026, 2, 1))
