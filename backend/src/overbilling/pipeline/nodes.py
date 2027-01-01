"""The graph's steps. State holds only JSON, so a checkpoint can be read by eye."""

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol, TypedDict

from langgraph.runtime import Runtime
from psycopg_pool import ConnectionPool
from pydantic import TypeAdapter

from overbilling import records
from overbilling.baseline import match_supplier, normalise_reference
from overbilling.clause_patterns import read_clause
from overbilling.engine import (
    CaseFile,
    assess,
    decide,
    normalise_name,
    slot,
)
from overbilling.invoice_pdf import read_invoice
from overbilling.llm import SchemaFailure, Tier, embeddings
from overbilling.llm.meter import BudgetExceeded, Meter, Step, elapsed_ms
from overbilling.llm.wire import ClauseWire, InvoiceWire, RuleWire, to_rule
from overbilling.models import (
    AmbiguousTerm,
    Assessment,
    Clause,
    Decision,
    ErrorType,
    Invoice,
    LineKind,
    OpenQuestion,
    Rule,
    Surcharge,
    VolumeTier,
)
from overbilling.pipeline.letter import write_letter
from overbilling.pipeline.reading import (
    adds_up,
    changed_lines,
    figures,
    objections,
    reconcile,
    same_totals,
    verified_reading,
)
from overbilling.pipeline.tracing import Tracer
from overbilling.retrieval import amendment_clauses, search_clauses
from overbilling.settings import Settings

log = logging.getLogger(__name__)

RULES: TypeAdapter[list[Rule]] = TypeAdapter(list[Rule])
TEXT_LIMIT = 20_000
THREADS = 4
ALWAYS_SEARCHED = (
    "discount on the goods on an invoice",
    "no other charges may be added unless the contract lists them",
)
# a word or a number, with its decimal points and thousands separators
TOKEN = re.compile(r"(?:\d[.,](?=\d)|\w)+")
PRICE_ERRORS = {ErrorType.WRONG_UNIT_PRICE, ErrorType.MISSED_VOLUME_TIER}


class State(TypedDict, total=False):
    pdf: str
    invoice_id: str | None
    invoice: dict[str, Any] | None
    missing: list[str]
    reading_doubt: str | None
    supplier_id: str | None
    order_id: str | None
    corrected_order_id: str | None
    clause_ids: list[str]
    extra_clause_ids: list[str]
    rules: list[dict[str, Any]]
    rule_questions: list[dict[str, Any]]
    budget_exhausted: bool
    assessment: dict[str, Any]
    before_investigation: dict[str, Any] | None
    investigation: dict[str, Any] | None
    decision: str
    dispute_draft: str | None


class BadPdf(Exception):
    pass


@dataclass
class Context:
    pool: ConnectionPool
    meter: Meter
    tracer: Tracer
    settings: Settings
    check_only: bool = False


Node = Callable[[State, Context], tuple[dict[str, Any], dict[str, Any]]]


class GraphNode(Protocol):
    def __call__(self, state: State, *, runtime: Runtime[Context]) -> dict[str, Any]: ...


def traced(name: str, node: Node) -> GraphNode:
    """Records the step, with whatever the node says about it."""

    def run(state: State, *, runtime: Runtime[Context]) -> dict[str, Any]:
        started = time.monotonic()
        try:
            update, detail = node(state, runtime.context)
        except Exception as error:
            failed = {"error": type(error).__name__}
            runtime.context.tracer(Step(name, elapsed_ms(started), "error", detail=failed))
            raise
        runtime.context.tracer(Step(name, elapsed_ms(started), detail=detail))
        return update

    return run


def ingest(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        parsed = read_invoice(Path(state["pdf"]))
    except Exception as error:
        log.warning("unreadable PDF %s", state["pdf"], exc_info=True)
        raise BadPdf("The file could not be read as a PDF.") from error

    second = None
    objected = objections(parsed)
    asked = (
        bool(parsed.missing or not parsed.totals_agree)
        and bool(parsed.text.strip())
        and not objected
    )
    if asked:
        payload = {"text": parsed.text[:TEXT_LIMIT]}
        tiers: tuple[Tier, ...] = ("cheap", "strong")
        for tier in tiers:
            try:
                wire = context.meter.structured(
                    "read_invoice",
                    tier,
                    payload,
                    InvoiceWire,
                    node="ingest",
                    retried=tier == "strong",
                    accept=lambda answer: verified_reading(answer, parsed.text) is not None,
                )
            except SchemaFailure:
                continue
            except BudgetExceeded:
                break
            second = verified_reading(wire, parsed.text)
            # an empty reading is a model with nothing to say, not one worth asking again
            if second or not wire.lines:
                break

    invoice = reconcile(parsed, second)
    doubt = None
    if invoice and objected:
        doubt = f"The invoice could not be read with confidence: {', '.join(objected)}."
    elif invoice and parsed.invoice is None:
        # nothing checks the model's figures, and a wrong one need not look wrong
        doubt = "Only the model could read this page; check its figures."
    elif invoice and second and parsed.invoice:
        first = parsed.invoice
        # a repair can take away an arithmetic error that is really on the page
        repaired = invoice.lines != first.lines
        turned_down = adds_up(second) and bool(changed_lines(first, second))
        if not parsed.totals_agree and not same_totals(first, second):
            doubt = "Two readings of the invoice give different totals."
        elif repaired or turned_down:
            doubt = "The two readings of the invoice give different lines."
    detail = {
        "missing": parsed.missing,
        "totals_agree": parsed.totals_agree,
        "pages": parsed.pages,
        "second_reading": "used"
        if invoice is not None and invoice != parsed.invoice
        else "not used"
        if asked
        else "not needed",
    }
    return {
        "invoice": invoice.model_dump(mode="json") if invoice else None,
        "missing": parsed.missing,
        "reading_doubt": doubt,
    }, detail


def match(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    invoice = Invoice.model_validate(state["invoice"])
    with context.pool.connection() as conn:
        supplier = match_supplier(invoice.supplier_name, records.suppliers(conn))
        order = None
        if supplier:
            reference = state.get("corrected_order_id") or invoice.po_reference or ""
            bare = normalise_reference(reference)
            for wanted in (reference, f"PO{bare}") if bare else ():
                order = records.get_purchase_order(conn, wanted, supplier_id=supplier)
                if order:
                    break
    update = {"supplier_id": supplier, "order_id": order.id if order else None}
    return update, dict(update)


def _queries(invoice: Invoice) -> list[str]:
    queries = []
    for line in invoice.lines:
        if line.kind is LineKind.GOODS:
            queries.append(f"unit price for {line.sku or ''} {line.description}")
        elif line.kind is LineKind.FEE:
            queries.append(f"{line.description} charge")
    return [query[:400] for query in (*queries, *ALWAYS_SEARCHED)]


def retrieve(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    invoice = Invoice.model_validate(state["invoice"])
    supplier, order_id = state.get("supplier_id"), state.get("order_id")
    if not supplier or not order_id:
        return {"clause_ids": []}, {"skipped": "no purchase order"}

    started = time.monotonic()
    queries = _queries(invoice)
    tokens: list[int] = []
    collecting = embeddings.tokens_used.set(tokens)
    try:
        with context.pool.connection() as conn:
            order = records.get_purchase_order(conn, order_id, supplier_id=supplier)
            assert order
            found: list[str] = []
            searched: set[str] = set()
            context.meter.check_budget(queries)
            for query in queries:
                hits = search_clauses(
                    conn,
                    supplier_id=supplier,
                    contract_id=order.contract_id,
                    query=query,
                    as_of=invoice.invoice_date,
                )
                searched.update(hit.clause.id for hit in hits)
            amendments = amendment_clauses(conn, order.contract_id, invoice.invoice_date)
            found += [clause.id for clause in amendments]
            extra = records.get_clauses(
                conn, state.get("extra_clause_ids", []), supplier_id=supplier
            )
            found += [c.id for c in extra if c.contract_id == order.contract_id]
            found += searched
    except BudgetExceeded:
        return {"clause_ids": [], "budget_exhausted": True}, {"skipped": "budget used"}
    finally:
        embeddings.tokens_used.reset(collecting)
    context.meter.embedded("retrieve", sum(tokens), started)
    clause_ids = sorted(set(found))
    detail = {"queries": queries, "clause_ids": clause_ids, "search_clause_ids": sorted(searched)}
    return {"clause_ids": clause_ids}, detail


def _values(rule: Rule) -> list[Decimal]:
    dumped = rule.model_dump(exclude={"clause_id", "quote", "kind", "sku", "name", "tiers"})
    values = [value for value in dumped.values() if isinstance(value, Decimal)]
    if isinstance(rule, VolumeTier):
        values += [tier.unit_price for tier in rule.tiers]
    return values


def _quotes_whole_words(quote: str, clause_text: str) -> bool:
    """Verbatim, and not cut out of the middle of a word or number: "5%" out of "15%"."""
    words, text = " ".join(quote.split()), " ".join(clause_text.split())
    inside = {i for token in TOKEN.finditer(text) for i in range(token.start() + 1, token.end())}
    return bool(words) and any(
        not {found.start(), found.start() + len(words)} & inside
        for found in re.finditer(f"(?={re.escape(words)})", text)
    )


def rule_problem(rule: Rule, clause: Clause, *, words_allowed: bool) -> str | None:
    """Why a rule cannot be trusted as a reading of its clause, or None.

    words_allowed accepts a figure whose digits are elsewhere in the clause than the quote,
    for wordings that spell the number out next to the price.
    """
    text = f"{clause.heading}\n{clause.text}"
    if not _quotes_whole_words(rule.quote, clause.text):
        return "quotes words that are not in the clause"
    sku = getattr(rule, "sku", None)
    if sku and sku not in text:
        return "names an item code that is not in the clause"
    if isinstance(rule, Surcharge) and normalise_name(rule.name) not in normalise_name(text):
        return "names a fee that is not in the clause"
    printed = figures(text if words_allowed else rule.quote)
    # zero stands for "no floor", "no threshold" and "delivery included"
    if any(value and value not in printed for value in _values(rule)):
        return "gives a figure that is not in the quoted words"
    if isinstance(rule, VolumeTier):
        # "more than 100" starts its tier at 101
        floors = (tier.min_quantity for tier in rule.tiers)
        if any(floor and not {floor, floor - 1} & printed for floor in floors):
            return "gives a quantity break that is not in the quoted words"
    return None


def _term(rule: Rule) -> dict[str, Any]:
    return rule.model_dump(exclude={"clause_id", "quote", "name"})


def unconfirmed(patterns: list[Rule], reading: list[Rule]) -> list[Rule]:
    """The pattern reader's terms that the model's reading does not bear out.

    An ambiguous one only needs the model to have said something about its slot.
    """
    differing: list[Rule] = []
    for expected in patterns:
        same = [rule for rule in reading if slot(rule) == slot(expected)]
        vague = isinstance(expected, AmbiguousTerm)
        if not same or (not vague and any(_term(rule) != _term(expected) for rule in same)):
            differing.append(expected)
    return differing


def _set_aside(clause: Clause, reading: list[Rule], disputed: list[Rule]) -> list[Rule]:
    """Drops both readings of a disputed term and leaves an ambiguous one in its slot.

    The engine then asks about it if the invoice uses that slot, and no older rate applies.
    """
    slots = {slot(rule) for rule in disputed}
    kept = [rule for rule in reading if slot(rule) not in slots]
    for rule in disputed:
        kind, key = slot(rule)
        # a missing fee exclusion needs no marker: the engine asks about the fee anyway
        if kind == "fee_exclusion":
            continue
        kept.append(
            AmbiguousTerm.model_validate(
                {
                    "clause_id": clause.id,
                    "quote": rule.quote,
                    "affects": kind,
                    "sku": key if kind in ("price", "cap") else None,
                    "reason": f"two readings of {clause.id} differ",
                }
            )
        )
    return kept


def _still_open(doubt: AmbiguousTerm, reading: list[Rule], patterns: list[Rule]) -> bool:
    kind, sku = slot(doubt)
    vague = {slot(rule) for rule in reading if isinstance(rule, AmbiguousTerm)}
    if (kind, sku) in vague:
        return False
    if sku is not None:
        return all(slot(rule) != (kind, sku) for rule in reading)
    # otherwise a doubt naming no item is answered by any definite term of its kind,
    # unless the pattern reader has the same doubt
    shared = any(isinstance(r, AmbiguousTerm) and slot(r) == (kind, None) for r in patterns)
    # fees are told apart by name, so a term for one says nothing about the others
    return shared or kind == "surcharge" or all(slot(rule)[0] != kind for rule in reading)


def read_rules(meter: Meter, clause: Clause, *, node: str) -> tuple[list[Rule], list[OpenQuestion]]:
    """Cheap model first; the strong one when the answer fails a check, is ambiguous or
    disagrees with the pattern reader."""
    payload = {
        "heading": clause.heading,
        "text": clause.text,
        "contract_id": clause.contract_id,
        "document_id": clause.document_id,
    }
    patterns = read_clause(clause).rules
    rules: list[Rule] = []
    doubts: list[AmbiguousTerm] = []
    problems: list[str] = ["could not be read into the required form"]
    tiers: tuple[Tier, ...] = ("cheap", "strong")
    for tier in tiers:
        words_allowed = tier == "strong"

        def accept(wire: ClauseWire, words_allowed: bool = words_allowed) -> bool:
            found, wrong = _checked(wire.rules, clause, words_allowed=words_allowed)
            return not wrong and not unconfirmed(patterns, found)

        try:
            wire = meter.structured(
                "interpret_clause",
                tier,
                payload,
                ClauseWire,
                node=node,
                about={"clause_id": clause.id},
                retried=tier == "strong",
                accept=accept,
            )
        except SchemaFailure:
            continue
        rules, problems = _checked(wire.rules, clause, words_allowed=words_allowed)
        doubts += [rule for rule in rules if isinstance(rule, AmbiguousTerm)]
        if accept(wire) and not any(isinstance(rule, AmbiguousTerm) for rule in rules):
            break
    questions = [
        OpenQuestion(
            code="unverified_quote",
            clause_id=clause.id,
            detail=f"A term read from {clause.id} {problem}, so it was not used.",
        )
        for problem in problems
    ]
    # the strong model saying nothing about a term does not settle the cheap one's doubt
    for doubt in doubts:
        if _still_open(doubt, rules, patterns):
            rules.append(doubt)
    disputed = unconfirmed(patterns, rules)
    return _set_aside(clause, rules, disputed) if disputed else rules, questions


def _checked(
    wires: list[RuleWire], clause: Clause, *, words_allowed: bool
) -> tuple[list[Rule], list[str]]:
    rules: list[Rule] = []
    problems: list[str] = []
    for wire in wires:
        try:
            rule = to_rule(wire, clause.id)
        except ValueError:
            problems.append(f"is not a complete {wire.kind} term")
            continue
        problem = rule_problem(rule, clause, words_allowed=words_allowed)
        if problem:
            problems.append(problem)
        else:
            rules.append(rule)
    return rules, problems


def _interpret(
    context: Context, clauses: list[Clause], on: date, node: str
) -> tuple[list[Rule], list[OpenQuestion]]:
    with ThreadPoolExecutor(THREADS) as threads:
        readings = list(threads.map(lambda c: read_rules(context.meter, c, node=node), clauses))
    rules: list[Rule] = []
    questions: list[OpenQuestion] = []
    for clause, (found, doubts) in zip(clauses, readings, strict=True):
        rules += found
        in_force = clause.effective_from <= on and (
            clause.effective_to is None or on <= clause.effective_to
        )
        if in_force:
            questions += doubts
    return rules, questions


def interpret(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    invoice = Invoice.model_validate(state["invoice"])
    supplier = state.get("supplier_id")
    with context.pool.connection() as conn:
        clauses = (
            records.get_clauses(conn, state["clause_ids"], supplier_id=supplier) if supplier else []
        )
    try:
        rules, questions = _interpret(context, clauses, invoice.invoice_date, "interpret")
    except BudgetExceeded:
        return {"rules": [], "rule_questions": [], "budget_exhausted": True}, {
            "skipped": "budget used"
        }
    return {
        "rules": RULES.dump_python(rules, mode="json"),
        "rule_questions": [q.model_dump(mode="json") for q in questions],
    }, {"clauses": len(clauses), "rules": len(rules), "rejected": len(questions)}


def load_case(context: Context, supplier: str | None, order_id: str | None) -> CaseFile:
    if not supplier:
        return CaseFile(None, [], [])
    with context.pool.connection() as conn:
        order = (
            records.get_purchase_order(conn, order_id, supplier_id=supplier) if order_id else None
        )
        return CaseFile(
            order=order,
            deliveries=records.get_deliveries(conn, order.id, supplier_id=supplier)
            if order
            else [],
            past_invoices=records.past_invoices(conn, supplier_id=supplier),
        )


def _lapsed_clauses(
    context: Context, invoice: Invoice, case: CaseFile, assessment: Assessment
) -> list[Clause]:
    """Ended terms for the items billed above the contract, so an old rate can be named."""
    order = case.order
    if order is None:
        return []
    priced = {f.line_no for f in assessment.findings if f.error_type in PRICE_ERRORS}
    skus = sorted({line.sku for line in invoice.lines if line.line_no in priced and line.sku})
    if not skus:
        return []
    started = time.monotonic()
    tokens: list[int] = []
    collecting = embeddings.tokens_used.set(tokens)
    found: dict[str, Clause] = {}
    try:
        with context.pool.connection() as conn:
            context.meter.check_budget([f"unit price for {sku}" for sku in skus])
            for sku in skus:
                for hit in search_clauses(
                    conn,
                    supplier_id=order.supplier_id,
                    contract_id=order.contract_id,
                    query=f"unit price for {sku}",
                    as_of=invoice.invoice_date,
                    lapsed=True,
                ):
                    if re.search(rf"(?<![\w-]){re.escape(sku)}(?![\w-])", hit.clause.text):
                        found[hit.clause.id] = hit.clause
    finally:
        embeddings.tokens_used.reset(collecting)
    context.meter.embedded("calculate", sum(tokens), started)
    return [found[key] for key in sorted(found)]


def _not_assessed(invoice: Invoice, question: OpenQuestion) -> Assessment:
    return Assessment(
        billed=invoice.subtotal,
        expected=invoice.subtotal,
        overbilled=Decimal("0.00"),
        findings=[],
        open_questions=[question],
    )


def _findings_kept(before: Assessment, after: Assessment) -> bool:
    def keys(assessment: Assessment) -> set[tuple[ErrorType, int | None, Decimal]]:
        return {(f.error_type, f.line_no, f.overbilled) for f in assessment.findings}

    return keys(before) <= keys(after)


def calculate(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    invoice = Invoice.model_validate(state["invoice"])
    supplier = state.get("supplier_id")
    rules = RULES.validate_python(state.get("rules", []))
    doubts = [OpenQuestion.model_validate(q) for q in state.get("rule_questions", [])]
    if reading := state.get("reading_doubt"):
        doubts.insert(0, OpenQuestion(code="unreadable_invoice", detail=reading))
    case = load_case(context, supplier, state.get("order_id"))
    exhausted = state.get("budget_exhausted", False)
    with context.pool.connection() as conn:
        clause_list = (
            records.get_clauses(conn, state["clause_ids"], supplier_id=supplier) if supplier else []
        )
    clauses = {clause.id: clause for clause in clause_list}

    assessment = assess(invoice, rules, clauses, case)
    lapsed: list[Clause] = []
    if not exhausted:
        try:
            lapsed = [
                c
                for c in _lapsed_clauses(context, invoice, case, assessment)
                if c.id not in clauses
            ]
            older, _ = _interpret(context, lapsed, invoice.invoice_date, "calculate")
            rules += older
            clauses |= {clause.id: clause for clause in lapsed}
            assessment = assess(invoice, rules, clauses, case)
        except BudgetExceeded:
            # without them an old rate is reported as a wrong price; the amount is the same
            lapsed = []

    questions = list(assessment.open_questions)
    if not supplier:
        questions.insert(
            0,
            OpenQuestion(
                code="unknown_supplier",
                detail=f"No supplier on record is named {invoice.supplier_name!r}.",
            ),
        )
    questions += [q for q in doubts if q not in questions]
    assessment = assessment.model_copy(update={"open_questions": questions})
    if exhausted:
        assessment = _not_assessed(
            invoice,
            OpenQuestion(
                code="budget_exhausted",
                detail="The run's budget was used up before the contract terms were read.",
            ),
        )

    update: dict[str, Any] = {
        "assessment": assessment.model_dump(mode="json"),
        "rules": RULES.dump_python(rules, mode="json"),
        "clause_ids": sorted(clauses),
    }
    detail: dict[str, Any] = {
        "findings": len(assessment.findings),
        "open_questions": [q.code for q in assessment.open_questions],
        "lapsed_clause_ids": [c.id for c in lapsed],
    }
    # After an investigation that did not change the order, findings may be added, never lost.
    before = state.get("before_investigation")
    if before and not state.get("corrected_order_id"):
        earlier = Assessment.model_validate(before["assessment"])
        if exhausted or not _findings_kept(earlier, assessment):
            update["assessment"] = before["assessment"]
            update["rules"] = before["rules"]
            detail["kept_earlier_assessment"] = True
    return update, detail


def decide_node(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    if state["invoice"] is None:
        zero = Decimal("0.00")
        question = OpenQuestion(
            code="unreadable_invoice", detail=f"Could not read: {', '.join(state['missing'])}."
        )
        assessment = Assessment(
            billed=zero, expected=zero, overbilled=zero, findings=[], open_questions=[question]
        )
    else:
        assessment = Assessment.model_validate(state["assessment"])
    decision = decide(assessment)
    return {
        "assessment": assessment.model_dump(mode="json"),
        "decision": decision.value,
    }, {"decision": decision.value, "overbilled": str(assessment.overbilled)}


def draft(state: State, context: Context) -> tuple[dict[str, Any], dict[str, Any]]:
    if state["decision"] != Decision.DISPUTE:
        return {"dispute_draft": None}, {"skipped": "nothing to dispute"}
    invoice = Invoice.model_validate(state["invoice"])
    assessment = Assessment.model_validate(state["assessment"])
    text, source = write_letter(context.meter, invoice, assessment)
    return {"dispute_draft": text}, {"prose": source}


def clean(state: State) -> bool:
    assessment = state["assessment"]
    return not assessment["findings"] and not assessment["open_questions"]
