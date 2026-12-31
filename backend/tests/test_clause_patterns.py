import json
import time
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from overbilling.clause_patterns import read_clause
from overbilling.contract_pdf import ContractDocument, read_clauses
from overbilling.engine import quote_is_verbatim
from overbilling.models import Clause

DATA = Path(__file__).parents[2] / "data" / "v1"


@cache
def dev_clause(clause_id: str) -> Clause:
    document_id = clause_id.split("#")[0]
    records = json.loads((DATA / "records.json").read_text())
    entry = next(d for d in records["contract_documents"] if d["id"] == document_id)
    document = ContractDocument.model_validate(entry)
    return next(c for c in read_clauses(DATA / document.pdf, document) if c.id == clause_id)


def clause(text: str, heading: str = "Terms") -> Clause:
    return Clause(
        id="CON-9#1.1",
        document_id="CON-9",
        contract_id="CON-9",
        supplier_id="SUP-99",
        document_kind="base",
        section="1.1",
        heading=heading,
        text=text,
        effective_from=date(2025, 1, 1),
    )


def terms(source: Clause) -> list[dict[str, Any]]:
    rules = read_clause(source).rules
    assert all(quote_is_verbatim(r.quote, source.text) for r in rules)
    return [r.model_dump(exclude={"clause_id", "quote", "reason"}) for r in rules]


def fixed(sku: str, price: str) -> dict[str, Any]:
    return {"kind": "fixed_price", "sku": sku, "unit_price": Decimal(price)}


def bands(sku: str, *pairs: tuple[int, str]) -> dict[str, Any]:
    tiers = [{"min_quantity": Decimal(q), "unit_price": Decimal(p)} for q, p in pairs]
    return {"kind": "volume_tier", "sku": sku, "tiers": tiers}


def discount(percent: str, minimum: str) -> dict[str, Any]:
    return {
        "kind": "discount",
        "percent": Decimal(percent),
        "min_goods_subtotal": Decimal(minimum),
    }


def cap(sku: str, amount: str) -> dict[str, Any]:
    return {"kind": "cap", "sku": sku, "max_amount": Decimal(amount)}


def surcharge(name: str, percent: str | None = None, amount: str | None = None) -> dict[str, Any]:
    return {
        "kind": "surcharge",
        "name": name,
        "max_percent_of_goods": None if percent is None else Decimal(percent),
        "max_amount": None if amount is None else Decimal(amount),
    }


def freight(amount: str, free_from: str | None = None) -> dict[str, Any]:
    return {
        "kind": "freight",
        "max_amount": Decimal(amount),
        "free_from_goods_subtotal": None if free_from is None else Decimal(free_from),
    }


def vague(affects: str, sku: str | None = None) -> dict[str, Any]:
    return {"kind": "ambiguous", "affects": affects, "sku": sku}


NO_OTHER_CHARGES = {"kind": "fee_exclusion"}


@pytest.mark.parametrize(
    ("clause_id", "expected"),
    [
        ("CON-1001#2.1", fixed("PK-CTN-430", "2.35")),
        ("CON-1001#2.3", fixed("PK-MAIL-C4", "0.6400")),
        ("CON-1002#2.5", fixed("QL-ETOH-5L", "27.40")),
        ("CON-1003-A1#1.1", fixed("MF-WIN-HR", "34.72")),
        ("CON-1001#2.2", bands("PK-TAPE-48", (0, "3.10"), (160, "2.88"), (450, "2.67"))),
        ("CON-1001#2.4", bands("PK-LBL-100", (0, "0.0385"), (13000, "0.0358"), (36000, "0.0331"))),
        ("CON-1001#3.1", discount("3", "1800")),
        ("CON-1001#3.2", cap("PK-WRAP-500", "695.60")),
        ("CON-1001#4.1", freight("65.00")),
        ("CON-1002#4.1", freight("55.00", "1500")),
        ("CON-1003#4.1", freight("0")),
        ("CON-1001#4.2", surcharge("fuel surcharge", percent="4")),
        ("CON-1002#4.2", surcharge("cold-chain handling", amount="38.00")),
        ("CON-1008#4.2", surcharge("service call-out charge", percent="2")),
        ("CON-1001#4.3", NO_OTHER_CHARGES),
        ("CON-1002#2.7", vague("price", "QL-BUF-CUS")),
        ("CON-1005#3.3", vague("cap", "PF-HAMP-SE")),
        ("CON-1007#4.3", vague("surcharge")),
        ("CON-1008#4.1", vague("freight")),
    ],
)
def test_dev_wordings(clause_id: str, expected: dict[str, Any]) -> None:
    assert terms(dev_clause(clause_id)) == [expected]


@pytest.mark.parametrize(
    "clause_id", ["CON-1001#1.2", "CON-1001#5.1", "CON-1001#5.3", "CON-1002#5.3"]
)
def test_dev_clauses_without_a_price_term(clause_id: str) -> None:
    assert terms(dev_clause(clause_id)) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Each AB-10 costs 4.50 GBP per box.", fixed("AB-10", "4.50")),
        (
            "Price per item for code AB-10: 1-99 units £5.00; 100+ units £4.50.",
            bands("AB-10", (1, "5.00"), (100, "4.50")),
        ),
        ("A 2.5 percent discount applies to orders of EUR 750 and above.", discount("2.5", "750")),
        ("Charges for item AB-10 shall be capped at 900 USD per invoice.", cap("AB-10", "900")),
        (
            "The Supplier may charge a handling fee of up to $12.50.",
            surcharge("handling fee", amount="12.50"),
        ),
        (
            "Shipping is free for orders over $400; otherwise it costs at most $30.",
            freight("30", "400"),
        ),
        ("A customary discount will be given to regular buyers.", vague("discount")),
        (
            "Item AB-10 is priced at $5.00 for the first 100 units "
            "and $4.00 for each additional unit.",
            vague("price", "AB-10"),
        ),
    ],
)
def test_other_wordings(text: str, expected: dict[str, Any]) -> None:
    assert terms(clause(text)) == [expected]


@pytest.mark.parametrize(
    "text",
    [
        "The Supplier's liability under this Agreement shall not exceed USD 50,000.",
        "Interest on overdue sums accrues at 4% a year above the base rate.",
        "The Supplier shall maintain insurance cover of not less than £1,000,000.",
        "The minimum order value is $250.",
        "The Buyer's credit limit is USD 20,000.",
        "A discount of 2% applies to invoices paid within 10 days.",
        "Goods are delivered to the address on the order.",
    ],
)
def test_money_that_is_not_a_price_term(text: str) -> None:
    assert terms(clause(text)) == []


def test_a_threshold_that_cannot_be_read_is_not_guessed() -> None:
    # the printed quantity is in scientific notation, so the band has no readable floor
    assert terms(dev_clause("CON-1005#2.4")) == [vague("price", "PF-STIR-BR")]


@pytest.mark.parametrize(
    "piece", ["a ", "no charge ", "AB-", "1,", "$1 ", "may add a ", "not ", "- 1 to "]
)
def test_long_hostile_text_is_read_quickly(piece: str) -> None:
    started = time.perf_counter()
    read_clause(clause((piece * 40_000)[:100_000], heading=piece * 50))
    assert time.perf_counter() - started < 2
