import copy
import json
import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from reportlab.pdfgen.canvas import Canvas

from overbilling import records
from overbilling.invoice_pdf import ParsedInvoice, read_invoice
from overbilling.llm import Usage
from overbilling.llm.meter import Meter
from overbilling.llm.scripted import ScriptedProvider
from overbilling.llm.wire import InvoiceWire
from overbilling.models import (
    Assessment,
    CalculationStep,
    Decision,
    ErrorType,
    Finding,
    GroundTruth,
    Invoice,
)
from overbilling.pipeline import check_invoice, nodes
from overbilling.pipeline.investigate import order_refusal
from overbilling.pipeline.letter import prose_is_safe, write_letter
from overbilling.pipeline.reading import reconcile, verified_reading
from overbilling.settings import Settings

DATA = Path(__file__).parents[2] / "data" / "v1"
TRUTH = {
    entry["invoice_id"]: GroundTruth.model_validate(entry)
    for entry in json.loads((DATA / "truth" / "dev.json").read_text())
}


def pdf(invoice_id: str) -> Path:
    return DATA / "invoices" / f"{invoice_id}.pdf"


def planted(truth: GroundTruth) -> list[tuple[str, int, Decimal]]:
    return sorted((e.error_type, e.line_no or 0, e.overbilled) for e in truth.errors)


def found(assessment: Assessment) -> list[tuple[str, int, Decimal]]:
    return sorted((f.error_type, f.line_no or 0, f.overbilled) for f in assessment.findings)


@pytest.fixture(scope="module")
def pool(database_url: str) -> Iterator[ConnectionPool]:
    with ConnectionPool(database_url, max_size=12) as opened:
        yield opened


def rows(pool: ConnectionPool) -> tuple[int, ...]:
    counts = []
    with pool.connection() as conn:
        for table in ("runs", "audit_log", "invoices", "trace_steps", "llm_cache"):
            row = conn.execute(f"SELECT count(*) FROM {table}".encode()).fetchone()
            assert row
            counts.append(row[0])
    return tuple(counts)


def test_every_dev_invoice_matches_truth_and_leaves_no_rows(pool: ConnectionPool) -> None:
    before = rows(pool)
    with ThreadPoolExecutor(4) as threads:
        results = dict(
            zip(TRUTH, threads.map(lambda i: check_invoice(pool, pdf(i)), TRUTH), strict=True)
        )

    wrong = {}
    for invoice_id, truth in TRUTH.items():
        result = results[invoice_id]
        got = (result.decision, found(result.assessment), result.assessment.overbilled)
        if got != (truth.expected_decision, planted(truth), truth.overbilled):
            wrong[invoice_id] = (truth.scenario, result.decision, found(result.assessment))
    assert wrong == {}
    assert rows(pool) == before

    for invoice_id, truth in TRUTH.items():
        nodes_run = [step.node for step in results[invoice_id].trace]
        assert "draft" not in nodes_run
        if truth.scenario == "clean":
            assert "investigate" not in nodes_run


def test_a_wrong_order_number_is_corrected_in_the_open(pool: ConnectionPool) -> None:
    result = check_invoice(pool, pdf("INV-0044"))
    assert result.decision is Decision.APPROVE
    investigation = [
        s for s in result.trace if s.node == "investigate" and "stop_reason" in s.detail
    ]
    assert len(investigation) == 1
    assert investigation[0].detail["proposed_po"]
    assert investigation[0].detail["proposed_po"] != result.invoice.po_reference  # type: ignore[union-attr]


def correction_state(pool: ConnectionPool, invoice_id: str) -> dict[str, Any]:
    result = check_invoice(pool, pdf(invoice_id))
    assert result.invoice
    with pool.connection() as conn:
        [supplier] = [
            key
            for key, name in records.suppliers(conn).items()
            if name.lower() == result.invoice.supplier_name.lower()
        ]
    return {
        "invoice": result.invoice.model_dump(mode="json"),
        "assessment": result.assessment.model_dump(mode="json"),
        "supplier_id": supplier,
        "order_id": None,
    }


def test_code_refuses_a_proposed_order_that_does_not_earn_it(pool: ConnectionPool) -> None:
    state = correction_state(pool, "INV-0044")
    with pool.connection() as conn:
        mine = records.find_purchase_orders(conn, supplier_id=state["supplier_id"], limit=100)
        other = conn.execute(
            "SELECT id FROM purchase_orders WHERE supplier_id <> %s LIMIT 1",
            (state["supplier_id"],),
        ).fetchone()
    assert other
    context = nodes.Context(pool, None, None, Settings())  # type: ignore[arg-type]
    accepted = [o.id for o in mine if order_refusal(context, state, o.id) is None]

    assert len(accepted) == 1
    assert "not an order of this supplier" in str(order_refusal(context, state, other[0]))
    # once the cited order covers the items it may not be swapped
    cited = state | {"order_id": accepted[0]}
    assert "covers every billed item" in str(order_refusal(context, cited, mine[0].id))


def test_two_orders_that_fit_equally_leave_the_question_open(pool: ConnectionPool) -> None:
    state = correction_state(pool, "INV-0044")
    context = nodes.Context(pool, None, None, Settings())  # type: ignore[arg-type]
    with pool.connection() as conn:
        orders = records.find_purchase_orders(conn, supplier_id=state["supplier_id"], limit=100)
    [right] = [o.id for o in orders if order_refusal(context, state, o.id) is None]
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO purchase_orders SELECT 'PO-00001', supplier_id, contract_id, order_date,"
            " lines FROM purchase_orders WHERE id = %s",
            (right,),
        )
        conn.execute(
            "INSERT INTO deliveries SELECT 'DN-00001', 'PO-00001', delivered_on, note, lines"
            " FROM deliveries WHERE purchase_order_id = %s LIMIT 1",
            (right,),
        )
    try:
        result = check_invoice(pool, pdf("INV-0044"))
        assert result.decision is Decision.INSUFFICIENT_EVIDENCE
        assert [q.code for q in result.assessment.open_questions] == ["purchase_order_not_found"]
    finally:
        with pool.connection() as conn:
            conn.execute("DELETE FROM deliveries WHERE id = 'DN-00001'")
            conn.execute("DELETE FROM purchase_orders WHERE id = 'PO-00001'")


@pytest.mark.parametrize("kinds", [set(), {"base"}], ids=["nothing", "only-the-base-contract"])
def test_the_amendment_wins_when_search_misses_it(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch, kinds: set[str]
) -> None:
    search = nodes.search_clauses

    def miss(*args: Any, **kwargs: Any) -> Any:
        return [hit for hit in search(*args, **kwargs) if hit.clause.document_kind in kinds]

    monkeypatch.setattr(nodes, "search_clauses", miss)

    result = check_invoice(pool, pdf("INV-0023"))

    [finding] = result.assessment.findings
    assert (finding.line_no, finding.overbilled) == (2, Decimal("84.48"))
    assert finding.clause_id == "CON-1008-A1#1.1"
    assert result.decision is Decision.DISPUTE


def test_a_spent_budget_never_approves(pool: ConnectionPool) -> None:
    result = check_invoice(pool, pdf("INV-0002"), budget_usd=Decimal(0))
    assert TRUTH["INV-0002"].expected_decision is Decision.APPROVE
    assert result.decision is Decision.INSUFFICIENT_EVIDENCE
    assert "budget" in result.assessment.open_questions[-1].detail


def test_findings_survive_an_investigation_that_would_lose_them(pool: ConnectionPool) -> None:
    state = correction_state(pool, "INV-0023")
    [finding] = Assessment.model_validate(state["assessment"]).findings
    lost = Finding.model_validate(finding.model_dump() | {"line_no": 9})
    earlier = Assessment.model_validate(state["assessment"])
    earlier = earlier.model_copy(update={"findings": [lost]})
    with pool.connection() as conn:
        order = records.get_purchase_order(
            conn, state["invoice"]["po_reference"], supplier_id=state["supplier_id"]
        )
    assert order
    context = nodes.Context(pool, None, None, Settings())  # type: ignore[arg-type]
    before = {"assessment": earlier.model_dump(mode="json"), "rules": []}
    again = state | {
        "order_id": order.id,
        "clause_ids": [],
        "rules": [],
        "before_investigation": before,
        "budget_exhausted": True,
    }

    update, _ = nodes.calculate(again, context)  # type: ignore[arg-type]

    assert update["assessment"] == before["assessment"]


def test_a_blank_page_is_a_question_and_a_broken_file_an_error(
    pool: ConnectionPool, tmp_path: Path
) -> None:
    blank = tmp_path / "blank.pdf"
    page = Canvas(str(blank))
    page.showPage()
    page.save()
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7 nothing else")

    result = check_invoice(pool, blank)
    assert result.invoice is None
    assert result.decision is Decision.INSUFFICIENT_EVIDENCE
    assert [q.code for q in result.assessment.open_questions] == ["unreadable_invoice"]
    with pytest.raises(nodes.BadPdf):
        check_invoice(pool, broken)


def test_a_second_reading_counts_only_if_the_page_bears_it_out(tmp_path: Path) -> None:
    text = "Acme Ltd\nInvoice A-7 2026-03-04\nPO-1\nWidget 2 at 5.00 = 10.00\nTotal 10.00"
    reading = {
        "supplier_name": "Acme Ltd",
        "invoice_number": "A-7",
        "invoice_date": "2026-03-04",
        "po_reference": "PO-1",
        "currency": None,
        "subtotal": "10.00",
        "tax_rate_percent": None,
        "tax": None,
        "total": "10.00",
        "lines": [
            {
                "kind": "goods",
                "sku": None,
                "description": "Widget",
                "quantity": "2",
                "unit": None,
                "unit_price": "5",
                "amount": "10",
            }
        ],
    }

    def read(**changes: Any) -> Any:
        return verified_reading(InvoiceWire.model_validate(reading | changes), text)

    assert read() is not None
    for change in (
        {"total": "9.00"},
        {"invoice_number": "A-8"},
        {"po_reference": "PO-2"},
        {"invoice_date": "2026-04-04"},
        {"supplier_name": "Other Ltd"},
    ):
        assert read(**change) is None, change


MODEL_ONLY = {
    "supplier_name": "Acme Ltd",
    "invoice_number": "A-7",
    "invoice_date": "2026-03-04",
    "po_reference": "PO-1",
    "currency": "USD",
    "subtotal": "10.00",
    "tax_rate_percent": None,
    "tax": None,
    "total": "10.00",
    "lines": [
        {
            "kind": "goods",
            "sku": "WD-1",
            "description": "Blue widget",
            "quantity": "2",
            "unit": None,
            "unit_price": "5.00",
            "amount": "10.00",
        }
    ],
}
PAGE = "Acme Ltd\nInvoice A-7 2026-03-04 PO-1\nWD-1 Blue widget 2 5.00 10.00\nTotal USD 10.00"


@pytest.mark.parametrize(
    ("page", "changes", "read"),
    [
        (PAGE, {}, True),
        (PAGE + "\nAmount due USD 9000.00", {}, False),
        (
            "Acme Ltd\nInvoice A-7 2026-03-04 PO-1\nWD-1 Blue widget 2 5.00 10.00\nUSD 9000.00",
            {},
            False,
        ),
        (PAGE.replace("2 5.00 10.00", "2 5.00\nnote\n10.00"), {}, False),
        (PAGE, {"currency": "EUR"}, False),
        (PAGE.replace("Blue widget", "Red bolt"), {}, False),
    ],
    ids=["sound", "larger-total", "unlabelled-larger", "figures-apart", "currency", "description"],
)
def test_a_reading_only_the_model_made_must_be_laid_out_on_the_page(
    page: str, changes: dict[str, str], read: bool
) -> None:
    second = verified_reading(InvoiceWire.model_validate(MODEL_ONLY | changes), page)
    parsed = ParsedInvoice(
        invoice=None,
        missing=["lines"],
        totals_agree=False,
        line_boxes=[],
        text=page,
        pages=1,
    )

    assert (reconcile(parsed, second) is not None) is read
    hidden = parsed.model_copy(update={"missing": ["lines", "hidden text on page 1"]})
    assert reconcile(hidden, second) is None


def test_a_second_reading_cannot_change_the_total(tmp_path: Path) -> None:
    shutil.copy(pdf("INV-0001"), tmp_path / "a.pdf")
    parsed = read_invoice(tmp_path / "a.pdf")
    assert parsed.invoice and not parsed.totals_agree
    cheaper = parsed.invoice.model_copy(update={"total": Decimal("1.00")})

    assert reconcile(parsed, cheaper) == parsed.invoice


TAXED = (
    "Acme Ltd\nInvoice A-7 2026-03-04 PO-1\nWD-1 Blue widget 2 500.00 1,000.00\n"
    "Subtotal USD 1,000.00\nTax 10% 150.00\nTotal USD 1,150.00\nNote: the tax rate is 15"
)


def taxed(rate: str, unit_price: str = "500.00") -> dict[str, Any]:
    line = MODEL_ONLY["lines"][0] | {"unit_price": unit_price, "amount": "1000.00"}  # type: ignore[index]
    return MODEL_ONLY | {
        "subtotal": "1000.00",
        "tax_rate_percent": rate,
        "tax": "150.00",
        "total": "1150.00",
        "lines": [line],
    }


def parsed_as(reading: dict[str, Any], text: str, *, agree: bool = False) -> ParsedInvoice:
    lines = [{"line_no": n, **line, "unit": "each"} for n, line in enumerate(reading["lines"], 1)]
    invoice = Invoice.model_validate(reading | {"lines": lines})
    return ParsedInvoice(
        invoice=invoice, missing=[], totals_agree=agree, line_boxes=[], text=text, pages=1
    )


class Reads(ScriptedProvider):
    def __init__(self, reading: dict[str, Any]) -> None:
        self.reading = reading

    def structured(self, task: str, tier: Any, payload: Any, schema: Any) -> Any:
        return InvoiceWire.model_validate(self.reading), Usage()


def ingest_with(
    monkeypatch: pytest.MonkeyPatch, parsed: ParsedInvoice, second: dict[str, Any]
) -> dict[str, Any]:
    monkeypatch.setattr(nodes, "read_invoice", lambda path: parsed)
    meter = Meter(Reads(second), "text-embedding-3-small", lambda step: None, pool=None)
    context = nodes.Context(None, meter, None, Settings())  # type: ignore[arg-type]
    update, _ = nodes.ingest({"pdf": "a.pdf"}, context)
    return update


def test_a_note_cannot_talk_a_second_reading_out_of_a_tax_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed = parsed_as(taxed("10"), TAXED)

    update = ingest_with(monkeypatch, parsed, taxed("15"))

    assert update["invoice"]["tax_rate_percent"] == "10"
    assert "give different totals" in update["reading_doubt"]


def test_two_readings_that_agree_the_totals_are_wrong_raise_no_doubt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    update = ingest_with(monkeypatch, parsed_as(taxed("10"), TAXED), taxed("10"))

    assert update["invoice"]["tax_rate_percent"] == "10"
    assert update["reading_doubt"] is None


def test_a_second_reading_corrects_only_a_line_laid_out_on_the_page() -> None:
    parsed = parsed_as(taxed("15", unit_price="50.00"), TAXED)
    right = parsed_as(taxed("15"), TAXED).invoice
    assert right
    misplaced = right.model_copy(
        update={"lines": [right.lines[0].model_copy(update={"sku": None, "description": "Note"})]}
    )

    assert reconcile(parsed, right) == right
    assert reconcile(parsed, misplaced) == parsed.invoice


FREIGHT = (
    "Acme Ltd\nInvoice A-7 2026-03-04 PO-1\nFreight 2 30.00 70.00\n"
    "Subtotal USD 70.00\nTotal USD 70.00"
)


def freight(quantity: str, unit_price: str) -> dict[str, Any]:
    line = {
        "kind": "fee",
        "sku": None,
        "description": "Freight",
        "quantity": quantity,
        "unit": None,
        "unit_price": unit_price,
        "amount": "70.00",
    }
    totals = {"subtotal": "70.00", "tax_rate_percent": "0", "tax": "0", "total": "70.00"}
    return MODEL_ONLY | totals | {"lines": [line]}


def test_one_figure_cannot_be_read_as_both_the_price_and_the_amount() -> None:
    parsed = parsed_as(freight("2", "30.00"), FREIGHT)
    erased = parsed_as(freight("1", "70.00"), FREIGHT).invoice

    assert reconcile(parsed, erased) == parsed.invoice

    printed_twice = FREIGHT.replace("2 30.00 70.00", "1 70.00 70.00")
    parsed = parsed_as(freight("2", "30.00"), printed_twice)
    assert reconcile(parsed, erased) == erased


def test_a_repaired_line_is_put_to_the_reviewer(monkeypatch: pytest.MonkeyPatch) -> None:
    parsed = parsed_as(taxed("15", unit_price="50.00"), TAXED)

    update = ingest_with(monkeypatch, parsed, taxed("15"))

    assert update["invoice"]["lines"][0]["unit_price"] == "500.00"
    assert update["reading_doubt"] == "The two readings of the invoice give different lines."


@pytest.mark.parametrize("another_covers", [False, True], ids=["alone", "beside-a-cover"])
def test_a_short_delivery_on_the_right_order_is_the_quantity_finding(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch, another_covers: bool
) -> None:
    state = correction_state(pool, "INV-0044")
    context = nodes.Context(pool, None, None, Settings())  # type: ignore[arg-type]
    line = next(x for x in state["invoice"]["lines"] if x["kind"] == "goods")
    with pool.connection() as conn:
        orders = records.find_purchase_orders(conn, supplier_id=state["supplier_id"], limit=100)
        [right] = [o.id for o in orders if order_refusal(context, state, o.id) is None]
        before = conn.execute(
            "SELECT id, lines FROM deliveries WHERE purchase_order_id = %s ORDER BY id", (right,)
        ).fetchall()
    left = Decimal(line["quantity"]) - 2
    if not another_covers:
        alone = [order for order in orders if order.id == right]
        monkeypatch.setattr(records, "find_purchase_orders", lambda *args, **kwargs: alone)
    try:
        with pool.connection() as conn:
            for delivery_id, lines in copy.deepcopy(before):
                for item in lines:
                    if item["sku"] == line["sku"]:
                        item["quantity"], left = str(left), Decimal(0)
                conn.execute(
                    "UPDATE deliveries SET lines = %s WHERE id = %s", (Jsonb(lines), delivery_id)
                )

        result = check_invoice(pool, pdf("INV-0044"))
    finally:
        with pool.connection() as conn:
            for delivery_id, lines in before:
                conn.execute(
                    "UPDATE deliveries SET lines = %s WHERE id = %s", (Jsonb(lines), delivery_id)
                )

    if another_covers:
        assert result.decision is Decision.INSUFFICIENT_EVIDENCE
        assert [q.code for q in result.assessment.open_questions] == ["purchase_order_not_found"]
        return
    [finding] = result.assessment.findings
    assert finding.error_type == "quantity_above_delivery"
    assert finding.overbilled == 2 * Decimal(line["unit_price"])
    assert result.decision is Decision.DISPUTE


def test_an_invoice_already_billed_on_another_order_is_not_moved_to_a_new_one(
    pool: ConnectionPool,
) -> None:
    state = correction_state(pool, "INV-0044")
    invoice = state["invoice"]
    goods = [line for line in invoice["lines"] if line["kind"] == "goods"]
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO past_invoices VALUES"
            " ('PI-00001', %s, 'ELSEWHERE-1', %s, 'PO-00000', %s, %s)",
            (state["supplier_id"], invoice["invoice_date"], invoice["total"], Jsonb(goods)),
        )
    try:
        result = check_invoice(pool, pdf("INV-0044"))
    finally:
        with pool.connection() as conn:
            conn.execute("DELETE FROM past_invoices WHERE id = 'PI-00001'")

    assert result.decision is not Decision.APPROVE
    [step] = [s for s in result.trace if s.node == "investigate" and "stop_reason" in s.detail]
    assert step.detail["proposed_po"] is None


def test_the_retrieval_step_records_what_search_returned(
    pool: ConnectionPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hits() -> list[str]:
        result = check_invoice(pool, pdf("INV-0023"))
        step = next(s for s in result.trace if "clause_ids" in s.detail and s.node == "retrieve")
        assert set(step.detail["search_clause_ids"]) <= set(step.detail["clause_ids"])
        return list(step.detail["search_clause_ids"])

    assert hits()
    monkeypatch.setattr(nodes, "search_clauses", lambda conn, **query: [])
    # the amendments are still read, but search did not find them
    assert hits() == []


def test_the_letter_writes_money_and_error_names_for_a_reader() -> None:
    step = CalculationStep(
        label="Most the contract allows", expression="1712.40", result=Decimal("1712.40")
    )
    over = CalculationStep(
        label="Overbilled", expression="3457.10 - 1712.40", result=Decimal("1744.70")
    )
    finding = Finding(
        error_type=ErrorType.OVER_CAP,
        line_no=2,
        billed=Decimal("3457.10"),
        expected=Decimal("1712.40"),
        overbilled=Decimal("1744.70"),
        clause_id=None,
        quote=None,
        calculation=[step, over],
        explanation="QL-1000 is capped at 1712.40 per invoice; 1200 units were billed.",
    )
    assessment = Assessment(
        billed=Decimal("3457.10"),
        expected=Decimal("1712.40"),
        overbilled=Decimal("1744.70"),
        findings=[finding],
        open_questions=[],
    )
    invoice = parsed_as(taxed("15"), TAXED).invoice
    assert invoice

    meter = Meter(ScriptedProvider(), "text-embedding-3-small", lambda step: None, pool=None)
    letter, _ = write_letter(meter, invoice, assessment)

    for line in (
        "Line 2: Over the cap",
        "  QL-1000 is capped at 1,712.40 per invoice; 1200 units were billed.",
        "  Billed USD 3,457.10, due USD 1,712.40, difference USD 1,744.70",
        "  Most the contract allows: 1,712.40\n",
        "  Overbilled: 3,457.10 - 1,712.40 = 1,744.70",
        "Overbilled before tax: USD 1,744.70",
    ):
        assert line in letter, line
    assert prose_is_safe("We dispute 1,744.70 of this invoice.", invoice, assessment)
    assert not prose_is_safe("We dispute 1,744.71 of this invoice.", invoice, assessment)


def test_a_reading_only_the_model_made_is_never_left_unquestioned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unread = parsed_as(freight("2", "30.00"), FREIGHT).model_copy(
        update={"invoice": None, "missing": ["lines"]}
    )

    update = ingest_with(monkeypatch, unread, freight("1", "70.00"))

    assert update["invoice"]["lines"][0]["unit_price"] == "70.00"
    assert update["reading_doubt"] == "Only the model could read this page; check its figures."


def test_a_reading_that_is_turned_down_for_its_lines_is_still_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed = parsed_as(freight("2", "30.00"), FREIGHT)

    update = ingest_with(monkeypatch, parsed, freight("1", "70.00"))

    assert update["invoice"]["lines"][0]["quantity"] == "2"
    assert update["reading_doubt"] == "The two readings of the invoice give different lines."


def test_a_line_both_readings_agree_on_may_print_a_figure_once() -> None:
    text = (
        "Acme Ltd\nInvoice A-7 2026-03-04 PO-1\nWD-1 Blue widget 10 5.00 50.00\n"
        "Freight 20.00\nSubtotal USD 70.00\nTotal USD 70.00"
    )
    goods = MODEL_ONLY["lines"][0] | {"quantity": "10", "amount": "50.00"}  # type: ignore[index]
    once = goods | {
        "kind": "fee",
        "sku": None,
        "description": "Freight",
        "quantity": "1",
        "unit_price": "20.00",
        "amount": "20.00",
    }
    totals = {"subtotal": "70.00", "tax_rate_percent": "0", "tax": "0", "total": "70.00"}
    right = MODEL_ONLY | totals | {"lines": [goods, once]}
    wrong = right | {"lines": [goods | {"unit_price": "50.00"}, once]}
    repaired = parsed_as(right, text).invoice

    assert reconcile(parsed_as(wrong, text), repaired) == repaired
