"""The engine, given the generator's own rules, has to arrive at the recorded truth."""

from collections import Counter
from random import Random

import pytest

from overbilling.datagen.build import SPLITS, make_split, truth_for
from overbilling.datagen.cases import Numbers
from overbilling.datagen.plant import plant
from overbilling.engine import CaseFile, assess, decide
from overbilling.models import ErrorType

SEED = 20261


@pytest.fixture(scope="module")
def generated():
    numbers = Numbers(Random(f"{SEED}:ids"))
    return {split: make_split(split, SEED, numbers) for split in SPLITS}


def test_engine_reproduces_truth_for_every_invoice(generated):
    wrong = []
    checked = 0
    for split, (cases, records) in generated.items():
        for position, case in enumerate(cases):
            truth = truth_for(str(position), split, case)
            invoice = case.invoice
            if case.spec.scenario == "wrong_po_reference":
                # Finding the right order is the matcher's job, not the engine's.
                invoice = invoice.model_copy(update={"po_reference": case.orders[0].id})
            order = next((o for o in records["orders"] if o.id == invoice.po_reference), None)
            case_file = CaseFile(
                order,
                [d for d in records["deliveries"] if d.purchase_order_id == invoice.po_reference],
                [p for p in records["past"] if p.supplier_id == case.contract.supplier.id],
            )
            result = assess(invoice, case.contract.rules, case.contract.clauses, case_file)
            found = {(f.error_type, f.line_no): f.overbilled for f in result.findings}
            expected = {(e.error_type, e.line_no): e.overbilled for e in truth.errors}
            amount_ok = (
                result.overbilled == truth.overbilled if expected else result.overbilled <= 0
            )
            # An open question leaves nothing to compare the amount with.
            if truth.expected_decision == "insufficient_evidence":
                amount_ok = True
            if decide(result) != truth.expected_decision or found != expected or not amount_ok:
                wrong.append(
                    f"{split} {position} {truth.scenario}: expected {expected} "
                    f"{truth.overbilled}, got {found} {result.overbilled}"
                )
            checked += 1
    assert checked == 180
    assert not wrong, "\n".join(wrong)


def test_every_error_that_can_be_planted_is_found_to_the_cent(generated):
    wrong = []
    over_cap = Counter()
    for split, (cases, records) in generated.items():
        for position, case in enumerate(cases):
            if case.spec.scenario != "clean":
                continue
            contract = case.contract
            order = case.orders[0]
            ledger = [p for p in records["past"] if p.supplier_id == contract.supplier.id]
            for error_type in ErrorType:
                for seed in range(8):
                    result = plant(
                        case.invoice,
                        error_type,
                        contract.rules,
                        contract.clauses,
                        order,
                        [d for d in records["deliveries"] if d.purchase_order_id == order.id],
                        ledger,
                        Random(seed),
                    )
                    if result is None:
                        continue
                    invoice, error = result
                    over_cap[split] += error_type is ErrorType.OVER_CAP and seed == 0
                    reference = invoice.po_reference
                    case_file = CaseFile(
                        next(o for o in records["orders"] if o.id == reference),
                        [d for d in records["deliveries"] if d.purchase_order_id == reference],
                        ledger,
                    )
                    found = assess(invoice, contract.rules, contract.clauses, case_file).findings
                    got = [(f.error_type, f.line_no, f.overbilled) for f in found]
                    if got != [(error.error_type, error.line_no, error.overbilled)]:
                        wrong.append(f"{split} {position} {error_type} seed {seed}: {error} {got}")
    assert not wrong, "\n".join(wrong)
    assert over_cap["dev"] >= 3 and over_cap["heldout"] >= 2
