"""Hybrid clause search: vector and full-text lists, reciprocal rank fusion, then a rerank."""

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, LiteralString

import psycopg
from psycopg.rows import dict_row

from overbilling.llm.embeddings import embed, embedding_model
from overbilling.models import Clause
from overbilling.records import CLAUSE_COLUMNS

RRF_K = 60
CANDIDATES = 20
SKU = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)+\b")
PRICE_WORDING = re.compile(
    r"\$|\bUSD\b|\d%|\b(price[ds]?|rate|discount|charge[ds]?|surcharge|freight)\b", re.IGNORECASE
)
STOPWORDS = {"a", "an", "and", "for", "from", "in", "is", "of", "on", "or", "per", "the", "to"}


@dataclass(frozen=True)
class ScoredClause:
    clause: Clause
    score: float


def search_clauses(
    conn: psycopg.Connection,
    *,
    supplier_id: str,
    contract_id: str | None = None,
    query: str,
    as_of: date,
    k: int = 6,
    lapsed: bool = False,
    vectors: bool = True,
) -> list[ScoredClause]:
    """Clauses of documents in force on as_of, or with lapsed=True of documents ended before it.

    vectors=False searches by words only and calls no embedding model.
    """
    fused = _fused(conn, supplier_id, contract_id, query, as_of, lapsed, vectors)
    return _rerank(query, fused)[:k]


def amendment_clauses(conn: psycopg.Connection, contract_id: str, as_of: date) -> list[Clause]:
    """Every clause of the amendments in force, so a search miss cannot hide an amendment."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            f"""
            SELECT {CLAUSE_COLUMNS} FROM clauses c JOIN contract_documents d ON d.id = c.document_id
            WHERE d.contract_id = %(contract)s AND d.kind = 'amendment'
              AND d.effective_from <= %(as_of)s
              AND (d.effective_to IS NULL OR d.effective_to >= %(as_of)s)
            ORDER BY d.amendment_no, c.id
            """,
            {"contract": contract_id, "as_of": as_of},
        ).fetchall()
    return [Clause.model_validate(row) for row in rows]


def _fused(
    conn: psycopg.Connection,
    supplier_id: str,
    contract_id: str | None,
    query: str,
    as_of: date,
    lapsed: bool,
    vectors: bool,
) -> list[ScoredClause]:
    dates: LiteralString = (
        "d.effective_to < %(as_of)s"
        if lapsed
        else "d.effective_from <= %(as_of)s"
        " AND (d.effective_to IS NULL OR d.effective_to >= %(as_of)s)"
    )
    matching: LiteralString = f"""
        SELECT {CLAUSE_COLUMNS} FROM clauses c JOIN contract_documents d ON d.id = c.document_id
        WHERE c.supplier_id = %(supplier)s
          AND (%(contract)s::text IS NULL OR c.contract_id = %(contract)s)
          AND {dates}
    """
    params: dict[str, Any] = {
        "supplier": supplier_id,
        "contract": contract_id,
        "as_of": as_of,
        "query": query,
        "candidates": CANDIDATES,
    }
    by_vector: LiteralString = f"""{matching}
          AND c.embedding_model = %(model)s
        ORDER BY c.embedding <=> %(vector)s::vector, c.id
        LIMIT %(candidates)s
    """
    # plainto_tsquery requires every word; a clause matching some of them should still rank.
    any_word: LiteralString = (
        "replace(plainto_tsquery('english', %(query)s)::text, ' & ', ' | ')::tsquery"
    )
    by_text: LiteralString = f"""{matching}
          AND c.search @@ {any_word}
        ORDER BY ts_rank(c.search, {any_word}) DESC, c.id
        LIMIT %(candidates)s
    """
    statements = [by_text]
    if vectors:
        params |= {"vector": str(embed([query])[0]), "model": embedding_model()}
        statements.insert(0, by_vector)
    clauses: dict[str, Clause] = {}
    scores: dict[str, float] = {}
    with conn.cursor(row_factory=dict_row) as cursor:
        for statement in statements:
            for rank, row in enumerate(cursor.execute(statement, params).fetchall(), start=1):
                clause = Clause.model_validate(row)
                clauses[clause.id] = clause
                scores[clause.id] = scores.get(clause.id, 0.0) + 1 / (RRF_K + rank)
    ranked = sorted(scores, key=lambda i: (-scores[i], i))
    return [ScoredClause(clauses[i], scores[i]) for i in ranked]


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - STOPWORDS


def _rerank(query: str, fused: list[ScoredClause]) -> list[ScoredClause]:
    """Adds small bonuses on the scale of one fusion rank list (at most 1/61 each)."""
    skus = set(SKU.findall(query))
    words = _words(query)

    def rescored(hit: ScoredClause) -> ScoredClause:
        text = f"{hit.clause.heading} {hit.clause.text}"
        bonus = (
            0.03 * bool(skus & set(SKU.findall(text)))
            + 0.02 * (len(words & _words(text)) / max(len(words), 1))
            + 0.003 * (hit.clause.document_kind == "amendment")
            + 0.005 * bool(PRICE_WORDING.search(text))
        )
        return ScoredClause(hit.clause, hit.score + bonus)

    return sorted(map(rescored, fused), key=lambda hit: (-hit.score, hit.clause.id))
