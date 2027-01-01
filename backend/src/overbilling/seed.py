"""Loads the committed dataset. Ground truth is never read."""

import hashlib
import json
from pathlib import Path
from typing import Any

import openai
import psycopg
from psycopg.types.json import Jsonb

from overbilling.contract_pdf import ContractDocument, read_clauses
from overbilling.llm.embeddings import embed, embedding_model

BATCH = 100


def seed(conn: psycopg.Connection, data_dir: Path) -> dict[str, int]:
    """Safe to run again: existing rows stay, and clauses are re-embedded if the model changed.

    pdf_path columns are relative to data_dir.
    """
    records = json.loads((data_dir / "records.json").read_text())
    invoices = json.loads((data_dir / "invoices.json").read_text())
    with conn.transaction():
        _load_records(conn, records)
        _load_clauses(conn, records["contract_documents"], data_dir)
        embedded = _embed_clauses(conn)
        for invoice in invoices:
            conn.execute(
                """
                INSERT INTO invoices (id, origin, split, pdf_path, sha256)
                VALUES (%s, 'dataset', %s, %s, %s) ON CONFLICT (id) DO NOTHING
                """,
                (
                    invoice["id"],
                    invoice["split"],
                    invoice["pdf"],
                    hashlib.sha256((data_dir / invoice["pdf"]).read_bytes()).hexdigest(),
                ),
            )
    counts = {"embedded": embedded}
    for table in ("suppliers", "clauses", "purchase_orders", "invoices"):
        row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
        assert row is not None
        counts[table] = row[0]
    return counts


def _load_records(conn: psycopg.Connection, records: dict[str, Any]) -> None:
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO suppliers (id, name) VALUES (%(id)s, %(name)s) ON CONFLICT DO NOTHING",
            records["suppliers"],
        )
        cursor.executemany(
            """
            INSERT INTO contract_documents (id, contract_id, supplier_id, kind, amendment_no,
                                            effective_from, effective_to, pdf_path)
            VALUES (%(id)s, %(contract_id)s, %(supplier_id)s, %(document_kind)s, %(amendment_no)s,
                    %(effective_from)s, %(effective_to)s, %(pdf)s)
            ON CONFLICT DO NOTHING
            """,
            records["contract_documents"],
        )
        cursor.executemany(
            """
            INSERT INTO purchase_orders (id, supplier_id, contract_id, order_date, lines)
            VALUES (%(id)s, %(supplier_id)s, %(contract_id)s, %(order_date)s, %(lines)s)
            ON CONFLICT DO NOTHING
            """,
            [order | {"lines": Jsonb(order["lines"])} for order in records["purchase_orders"]],
        )
        cursor.executemany(
            """
            INSERT INTO deliveries (id, purchase_order_id, delivered_on, note, lines)
            VALUES (%(id)s, %(purchase_order_id)s, %(delivered_on)s, %(note)s, %(lines)s)
            ON CONFLICT DO NOTHING
            """,
            [delivery | {"lines": Jsonb(delivery["lines"])} for delivery in records["deliveries"]],
        )
        cursor.executemany(
            """
            INSERT INTO past_invoices (id, supplier_id, invoice_number, invoice_date,
                                       purchase_order_id, total, lines)
            VALUES (%(id)s, %(supplier_id)s, %(invoice_number)s, %(invoice_date)s,
                    %(purchase_order_id)s, %(total)s, %(lines)s)
            ON CONFLICT DO NOTHING
            """,
            [past | {"lines": Jsonb(past["lines"])} for past in records["past_invoices"]],
        )


def _load_clauses(
    conn: psycopg.Connection, documents: list[dict[str, Any]], data_dir: Path
) -> None:
    loaded = {row[0] for row in conn.execute("SELECT DISTINCT document_id FROM clauses")}
    for document in map(ContractDocument.model_validate, documents):
        if document.id in loaded:
            continue
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO clauses (id, document_id, contract_id, supplier_id, section, heading,
                                     body)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        c.id,
                        c.document_id,
                        c.contract_id,
                        c.supplier_id,
                        c.section,
                        c.heading,
                        c.text,
                    )
                    for c in read_clauses(data_dir / document.pdf, document)
                ],
            )


def _embed_clauses(conn: psycopg.Connection) -> int:
    model = embedding_model()
    stale = conn.execute(
        "SELECT id, heading || E'\\n' || body FROM clauses"
        " WHERE embedding_model IS DISTINCT FROM %s ORDER BY id",
        (model,),
    ).fetchall()
    for start in range(0, len(stale), BATCH):
        batch = stale[start : start + BATCH]
        try:
            vectors = embed([text for _, text in batch])
        except openai.OpenAIError as error:
            # the client's message can quote the request and part of the key
            raise ValueError(
                f"Could not embed the contract clauses ({type(error).__name__}). Check"
                " OPENAI_API_KEY and EMBEDDING_MODEL, or leave OPENAI_API_KEY empty to use the"
                " scripted demo provider."
            ) from None
        with conn.cursor() as cursor:
            cursor.executemany(
                "UPDATE clauses SET embedding = %s::vector, embedding_model = %s WHERE id = %s",
                [
                    (str(vector), model, clause_id)
                    for (clause_id, _), vector in zip(batch, vectors, strict=True)
                ],
            )
    return len(stale)
