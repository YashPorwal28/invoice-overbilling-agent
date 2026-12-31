// What the fixture "check" concludes for each document.
import { cents, percentOf, sum, times, units } from "./documents.mjs";

const clause = (document_id, section, heading, text, from, to = null) => {
  const amendment = /-A(\d+)$/.exec(document_id);
  const supplier_id = { 1001: "SUP-001", 1002: "SUP-002", 1003: "SUP-003" }[document_id.slice(4, 8)];
  return {
    id: `${document_id}#${section}`, document_id, contract_id: document_id.slice(0, 8), supplier_id,
    document_kind: amendment ? "amendment" : "base", amendment_no: amendment ? Number(amendment[1]) : 0,
    section, heading, text, effective_from: from, effective_to: to,
  };
};

export const CLAUSES = Object.fromEntries([
  clause("CON-1001-A1", "2.1", "Valve pricing by quantity",
    "With effect from 1 January 2026 the price of the brass ball valve VLV-220 depends on the quantity ordered:\n1 to 199 units at USD 13.10 each; 200 to 499 units at USD 12.40 each; 500 units\nor more at USD 11.40 each. All units on an invoice line are charged at the price of the tier reached.",
    "2026-01-01"),
  clause("CON-1001", "3.2", "Gaskets", "The PTFE gasket kit (GSK-014) is supplied at USD 4.25 per kit, delivered.", "2025-04-01"),
  clause("CON-1001", "6.2", "Other charges",
    "No handling, packing, administration or other charge may be added to an invoice\nunless it is listed in this Agreement.", "2025-04-01"),
  clause("CON-1002", "4.2", "Order discount",
    "A discount of 2% applies to any invoice whose goods subtotal is USD 2,500.00 or more.", "2025-07-01", "2026-12-31"),
  clause("CON-1003", "4.1", "Discounts",
    "The Supplier will allow a customary discount on larger orders, in line with trade practice.", "2025-01-01"),
].map((c) => [c.id, c]));

const money = (value) => cents(value);
const step = (label, expression, result) => ({ label, expression, result });

function priceFinding(line, expectedPrice, type, clauseId, quote, explanation) {
  const billed = times(line.quantity, line.unit_price);
  const expected = times(line.quantity, expectedPrice);
  return {
    error_type: type, line_no: line.line_no, billed: money(billed), expected: money(expected),
    overbilled: money(billed - expected), clause_id: clauseId, quote, record_ids: [],
    calculation: [
      step("Billed for the line", `${line.quantity} x ${line.unit_price}`, money(billed)),
      step("Allowed at the contract price", `${line.quantity} x ${expectedPrice}`, money(expected)),
      step("Difference", `${money(billed)} - ${money(expected)}`, money(billed - expected)),
    ],
    explanation,
  };
}

const feeFinding = (line) => ({
  error_type: "unauthorised_fee", line_no: line.line_no, billed: line.amount, expected: "0.00",
  overbilled: line.amount, clause_id: "CON-1001#6.2",
  quote: "No handling, packing, administration or other charge may be added to an invoice unless it is listed in this Agreement.",
  record_ids: [],
  calculation: [
    step("Fee billed", `1 x ${line.unit_price}`, line.amount),
    step("Fee the contract allows", "not listed in the contract", "0.00"),
  ],
  explanation: `The contract lists no "${line.description}", so none of it can be charged.`,
});

function quantityFinding(line, delivered, price) {
  const billed = times(line.quantity, price);
  const expected = times(delivered, price);
  return {
    error_type: "quantity_above_delivery", line_no: line.line_no, billed: money(billed), expected: money(expected),
    overbilled: money(billed - expected), clause_id: null, quote: null, record_ids: ["PO-7731", "DEL-5512"],
    calculation: [
      step("Quantity billed", `on line ${line.line_no}`, line.quantity),
      step("Quantity delivered and not yet billed", "delivery DEL-5512", String(delivered)),
      step("Not delivered", `${line.quantity} - ${delivered}`, String(line.quantity - delivered)),
      step("Charged for goods not received", `${line.quantity - delivered} x ${price}`, money(billed - expected)),
    ],
    explanation: `${line.quantity} kits were billed but delivery DEL-5512 records ${delivered}.`,
  };
}

export function assess(doc) {
  const lines = doc.extracted.lines;
  const findings = [];
  const questions = [];
  if (doc.id === "inv-0001") {
    findings.push(
      priceFinding(lines[0], "11.40", "missed_volume_tier", "CON-1001-A1#2.1", "500 units or more at USD 11.40 each.",
        "500 units reaches the top tier, but the line was priced at the 200 to 499 rate of 12.40."),
      quantityFinding(lines[1], 200, "4.25"),
      feeFinding(lines[2]),
    );
    questions.push({
      code: "no_price_term", line_no: 3, clause_id: "CON-1001#6.2",
      detail: "The supplier's cover note mentions agreed pallet charges. No signed amendment allowing them is on file.",
    });
  }
  if (doc.id === "inv-0003") {
    questions.push({
      code: "ambiguous_term", line_no: null, clause_id: "CON-1003#4.1",
      detail: "The contract promises a \"customary discount\" without saying how much, so the amount due cannot be calculated.",
    });
  }
  if (doc.id === "inv-0004-price") {
    findings.push(priceFinding(lines[0], "12.40", "wrong_unit_price", "CON-1001-A1#2.1",
      "200 to 499 units at USD 12.40 each", "300 valves fall in the 200 to 499 tier, priced at 12.40 each."));
  }
  if (doc.id === "inv-0004-fee") findings.push(feeFinding(lines[2]));
  if (doc.id === "inv-0005") {
    const goods = units(doc.extracted.subtotal);
    const discount = money(percentOf(goods, 2));
    findings.push({
      error_type: "missed_discount", line_no: null, billed: doc.extracted.subtotal,
      expected: money(goods - units(discount)), overbilled: discount, clause_id: "CON-1002#4.2",
      quote: "A discount of 2% applies to any invoice whose goods subtotal is USD 2,500.00 or more.", record_ids: [],
      calculation: [
        step("Goods subtotal", "line 1", doc.extracted.subtotal),
        step("Discount due", `2% x ${doc.extracted.subtotal}`, discount),
        step("Discount given", "none on the invoice", "0.00"),
      ],
      explanation: "The goods subtotal is above 2,500.00 and the 2% discount was not applied.",
    });
  }
  const billed = units(doc.extracted.subtotal);
  const overbilled = sum(findings.map((f) => units(f.overbilled)));
  return { billed: money(billed), expected: money(billed - overbilled), overbilled: money(overbilled), findings, open_questions: questions };
}
