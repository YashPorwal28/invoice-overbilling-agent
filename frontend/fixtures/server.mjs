// A stand-in for the checking API, for working on the UI without the backend.
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { cents, DOCUMENTS, SUPPLIERS, times, units } from "./documents.mjs";
import { REPORTS, summary } from "./evals.mjs";
import { assess, CLAUSES } from "./runs.mjs";

const PORT = Number(process.env.PORT ?? 8101);
const PROVIDER = process.env.FIXTURE_PROVIDER ?? "scripted";
const RUN_MS = Number(process.env.FIXTURE_RUN_MS ?? 3000);
const TOKEN = process.env.API_TOKEN;

const asset = (name) => readFileSync(new URL(`./documents/${name}`, import.meta.url));
const BOXES = JSON.parse(asset("line-boxes.json"));
const records = new Map();
const runs = new Map();
const reviews = new Map();
const audit = [];

const log = (invoiceId, event, actor, payload = {}) =>
  audit.push({ id: audit.length + 1, invoiceId, event, actor, payload, created_at: new Date().toISOString() });

function trace(run, doc) {
  const model = (name) => (PROVIDER === "openai" ? name : "scripted");
  const price = (usd) => (PROVIDER === "openai" ? usd : "0.00000000");
  const clauseIds = Object.keys(run.clauses);
  const step = (node, latency, extra = {}, detail = {}) => ({
    node, model: null, prompt_version: null, input_tokens: 0, output_tokens: 0, cost_usd: "0.00000000",
    latency_ms: latency, status: "ok", detail, ...extra,
  });
  const steps = [
    step("ingest", 212, {}, { lines: doc.extracted.lines.length, totals_add_up: true }),
    step("match", 18, {}, { purchase_order: doc.extracted.po_reference }),
    step("retrieve", 164, {}, { clauses: clauseIds }),
    step("interpret", 940, { model: model("cheap-model"), prompt_version: "interpret-3", input_tokens: 1840, output_tokens: 312, cost_usd: price("0.00041200") }, { clauses_read: clauseIds.length }),
    step("calculate", 6, {}, { overbilled: run.assessment.overbilled }),
    step("decide", 2, {}, { decision: run.decision }),
  ];
  if (run.investigation) {
    steps.splice(5, 0, step("investigate", 1480, { model: model("strong-model"), prompt_version: "investigate-2", input_tokens: 3120, output_tokens: 405, cost_usd: price("0.00684000") }, { stop_reason: run.investigation.stop_reason }));
  }
  if (run.dispute_draft) {
    steps.push(step("draft", 705, { model: model("cheap-model"), prompt_version: "draft-1", input_tokens: 920, output_tokens: 188, cost_usd: price("0.00022800") }));
  }
  return steps.map((s, i) => ({ seq: i + 1, ...s }));
}

function complete(record) {
  const { doc, run } = record;
  const assessment = doc.unreadable
    ? { billed: "0.00", expected: "0.00", overbilled: "0.00", findings: [], open_questions: [{ code: "unreadable_invoice", line_no: null, clause_id: null, detail: "The fixture server does not read uploaded files." }] }
    : assess(doc.assessAs ? { ...doc, id: doc.assessAs } : doc);
  const decision = assessment.findings.length ? "dispute" : assessment.open_questions.length ? "insufficient_evidence" : "approve";
  const cited = [...assessment.findings, ...assessment.open_questions].map((f) => f.clause_id).filter(Boolean);
  Object.assign(run, {
    status: "awaiting_review", decision, assessment,
    clauses: Object.fromEntries(cited.map((id) => [id, CLAUSES[id]])),
    finished_at: new Date().toISOString(),
  });
  if (doc.id === "inv-0001") {
    run.investigation = {
      summary: "Checked the delivery record for the gasket kits and searched the contract for any pallet charge.",
      code_notes: [],
      steps: [
        { tool: "get_deliveries", arguments: { purchase_order_id: "PO-7731" }, result_excerpt: "DEL-5512, 12 Mar 2026: VLV-220 x 500, GSK-014 x 200. Carrier note: \"one pallet of kits held back\"." },
        { tool: "search_contract", arguments: { query: "pallet handling charge" }, result_excerpt: "CON-1001#6.2 No handling, packing, administration or other charge may be added..." },
      ],
      proposed_po: null,
      stop_reason: "finished",
    };
  }
  if (decision === "dispute") {
    const items = assessment.findings.map((f) => `- ${f.line_no ? `Line ${f.line_no}: ` : ""}${f.explanation} Overbilled USD ${f.overbilled}.`);
    run.dispute_draft = `Dear ${doc.supplier.name},\n\nWe cannot pay invoice ${doc.extracted.invoice_number} as issued.\n\n${items.join("\n")}\n\nThe total overbilled before tax is USD ${assessment.overbilled}. Please send a corrected invoice or a credit note.\n\nAccounts Payable`;
  }
  const steps = trace(run, doc);
  run.trace = steps;
  run.latency_ms = steps.reduce((total, s) => total + s.latency_ms, 0);
  const spent = steps.reduce((total, s) => total + BigInt(s.cost_usd.replace(".", "")), 0n);
  run.cost_usd = `${spent / 100000000n}.${String(spent % 100000000n).padStart(8, "0")}`;
  record.status = "needs_review";
  log(doc.id, "check_finished", "system", { run_id: run.id, decision, overbilled: assessment.overbilled });
}

function startRun(record, delay = RUN_MS) {
  const run = {
    id: randomUUID(), invoice_id: record.doc.id, provider: PROVIDER, status: "running", decision: null,
    assessment: null, rules: [], clauses: {}, investigation: null, dispute_draft: null, error: null,
    started_at: new Date().toISOString(), finished_at: null, cost_usd: "0.00000000", latency_ms: 0, review: null,
  };
  runs.set(run.id, run);
  record.run = run;
  record.status = "processing";
  log(record.doc.id, "check_started", "system", { run_id: run.id });
  if (delay) setTimeout(complete, delay, record);
  else complete(record);
  return run;
}

function add(doc, extra = {}) {
  const record = { doc, status: "received", origin: "dataset", run: null, planted: null, created_at: "2026-03-21T08:00:00Z", ...extra };
  records.set(doc.id, record);
  return record;
}

function applyReview(record, body) {
  const run = record.run;
  run.status = "completed";
  run.review = { action: body.action, reviewer: body.reviewer, comment: body.comment ?? "", dispute_text: body.dispute_text ?? null, created_at: new Date().toISOString() };
  const accepted = { approve: "approved", dispute: "disputed", insufficient_evidence: "on_hold" }[run.decision];
  record.status = { approve: accepted, edit: "disputed", reject: "on_hold" }[body.action];
  log(record.doc.id, `review_${body.action}`, body.reviewer, { comment: run.review.comment });
}

const doc = (id) => DOCUMENTS.find((d) => d.id === id);
for (const id of ["inv-0001", "inv-0002", "inv-0003", "inv-0004", "inv-0005"]) startRun(add(doc(id)), 0);
add(doc("inv-0006"));
applyReview(records.get("inv-0004"), { action: "approve", reviewer: "R. Okafor", comment: "Matches the order." });
applyReview(records.get("inv-0005"), { action: "approve", reviewer: "M. Lind" });

// A check that failed, then enough approved invoices to need a second page.
const failed = add({ id: "inv-0007", supplier: SUPPLIERS.calder, extracted: null }, { status: "failed" });
failed.run = { ...records.get("inv-0006").run, id: randomUUID(), invoice_id: "inv-0007", provider: PROVIDER, status: "failed", decision: null, assessment: null, clauses: {}, investigation: null, dispute_draft: null, error: "No text layer in the PDF.", cost_usd: "0.00000000", latency_ms: 40, started_at: "2026-03-21T08:00:00Z", finished_at: "2026-03-21T08:00:01Z", review: null, trace: [] };
runs.set(failed.run.id, failed.run);

for (let i = 0; i < 50; i++) {
  const supplier = Object.values(SUPPLIERS)[i % 3];
  const quantity = 100 + i * 7;
  const amount = cents(times(quantity, "1.35"));
  const id = `inv-${String(100 + i)}`;
  const filler = add({
    id, supplier,
    extracted: {
      invoice_number: `${supplier.name[0]}-${7000 + i}`, supplier_name: supplier.name, invoice_date: `2026-02-${String((i % 28) + 1).padStart(2, "0")}`,
      po_reference: `PO-${6000 + i}`, currency: "USD",
      lines: [{ line_no: 1, kind: "goods", sku: "GEN-001", description: "Workshop consumables", quantity: String(quantity), unit: "each", unit_price: "1.35", amount }],
      subtotal: amount, tax_rate_percent: "0", tax: "0.00", total: amount, notes: "",
    },
  }, { pages: 0, created_at: "2026-02-28T08:00:00Z" });
  startRun(filler, 0);
  applyReview(filler, { action: "approve", reviewer: "R. Okafor" });
}

function row({ doc, status, origin, run, created_at }) {
  const read = run?.assessment ? doc.extracted : null;
  return {
    id: doc.id, origin, status,
    invoice_number: read?.invoice_number ?? null,
    supplier: read ? doc.supplier : null,
    invoice_date: read?.invoice_date ?? null,
    currency: "USD",
    total: read?.total ?? null,
    decision: run?.decision ?? null,
    overbilled: run?.assessment?.overbilled ?? null,
    error_types: [...new Set(run?.assessment?.findings.map((f) => f.error_type) ?? [])],
    provider: run?.provider ?? null,
    run_id: run?.id ?? null,
    created_at,
  };
}

function detail(record) {
  const { doc, run, planted, pages } = record;
  const read = run?.assessment ? doc.extracted : null;
  const goods = read?.lines.filter((l) => l.kind === "goods") ?? [];
  const order = read && {
    id: read.po_reference, supplier_id: doc.supplier.id, contract_id: `CON-100${doc.supplier.id.slice(-1)}`, order_date: "2026-02-01",
    lines: goods.map((l) => ({ line_no: l.line_no, sku: l.sku, description: l.description, quantity: l.quantity, unit_price: l.unit_price })),
  };
  return {
    invoice: row(record),
    extracted: read,
    pages: pages ?? (doc.unreadable || !doc.extracted ? 0 : 1),
    line_boxes: BOXES[doc.asset ?? doc.id] ?? [],
    order,
    deliveries: order ? [{ id: "DEL-5512", purchase_order_id: order.id, delivered_on: "2026-03-12", note: "", lines: goods.map((l) => ({ sku: l.sku, quantity: l.quantity })) }] : [],
    planted,
    run,
  };
}

const BREAKS = { wrong_unit_price: "inv-0004-price", unauthorised_fee: "inv-0004-fee" };

function list(query) {
  const matches = [...records.values()].map(row).filter((r) => {
    const q = query.get("q")?.toLowerCase();
    return (
      (!query.get("decision") || r.decision === query.get("decision")) &&
      (!query.get("supplier") || r.supplier?.id === query.get("supplier")) &&
      (!query.get("error_type") || r.error_types.includes(query.get("error_type"))) &&
      (!query.get("origin") || r.origin === query.get("origin")) &&
      (!q || `${r.invoice_number} ${r.supplier?.name}`.toLowerCase().includes(q))
    );
  });
  const counts = {};
  for (const r of matches) counts[r.status] = (counts[r.status] ?? 0) + 1;
  const status = query.get("status");
  const items = status ? matches.filter((r) => r.status === status) : matches;
  const offset = Number(query.get("offset") ?? 0);
  return { items: items.slice(offset, offset + Number(query.get("limit") ?? 50)), total: items.length, counts, suppliers: Object.values(SUPPLIERS) };
}

async function handle(req, res) {
  const url = new URL(req.url, "http://fixtures");
  const parts = url.pathname.split("/").filter(Boolean).map(decodeURIComponent);
  const send = (status, body, type = "application/json") => {
    res.writeHead(status, { "Content-Type": type });
    res.end(type === "application/json" ? JSON.stringify(body) : body);
  };
  const fail = (status, detail) => send(status, { detail });

  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const raw = Buffer.concat(chunks);
  const post = req.method === "POST";
  if (post && TOKEN && req.headers.authorization !== `Bearer ${TOKEN}`) return fail(401, "Missing or wrong API token.");

  if (url.pathname === "/health") {
    return send(200, { status: "ok", provider: { id: PROVIDER, label: PROVIDER === "scripted" ? "scripted demo provider" : "OpenAI", cheap_model: "cheap-model", strong_model: "strong-model", embedding_model: "embedding-model" }, dataset_version: "fixture" });
  }
  const [root, resource, id, action, extra] = parts;
  if (root !== "api") return fail(404, "Not found.");

  if (resource === "evals") {
    if (!id) return send(200, REPORTS.map(summary));
    const report = REPORTS.find((r) => r.id === id);
    return report ? send(200, report) : fail(404, "No such report.");
  }

  if (resource === "runs") {
    const run = runs.get(id);
    if (!run) return fail(404, "No such run.");
    const { trace: steps } = run;
    const body = { ...run, trace: undefined };
    if (!action) return send(200, body);
    if (action === "trace") return send(200, steps ?? []);
    if (action === "review" && post) {
      const key = req.headers["idempotency-key"];
      if (!key) return fail(400, "Idempotency-Key is required.");
      const record = records.get(run.invoice_id);
      const previous = reviews.get(run.id);
      if (previous) {
        return previous.key === key && previous.body === raw.toString() ? send(200, previous.result) : fail(409, "This run has already been reviewed.");
      }
      if (run.status !== "awaiting_review") return fail(409, "This run is not waiting for review.");
      applyReview(record, JSON.parse(raw));
      const reviewed = { ...run, trace: undefined };
      const result = { run: reviewed, invoice: row(record) };
      reviews.set(run.id, { key, body: raw.toString(), result });
      return send(200, result);
    }
    return fail(404, "Not found.");
  }

  if (resource !== "invoices") return fail(404, "Not found.");
  if (!id) {
    if (!post) return send(200, list(url.searchParams));
    if (!raw.includes("%PDF")) return fail(415, "The file is not a PDF.");
    const uploaded = add({ id: `up-${randomUUID().slice(0, 8)}`, supplier: null, unreadable: true, extracted: { invoice_number: null, invoice_date: null, total: null, lines: [], po_reference: null } }, { origin: "upload", created_at: new Date().toISOString() });
    startRun(uploaded);
    return send(201, row(uploaded));
  }
  const record = records.get(id);
  if (!record) return fail(404, "No such invoice.");
  const file = record.doc.asset ?? record.doc.id;
  if (!action) {
    const body = detail(record);
    if (body.run) body.run = { ...body.run, trace: undefined };
    return send(200, body);
  }
  if (action === "pdf") return BOXES[file] ? send(200, asset(`${file}.pdf`), "application/pdf") : fail(404, "No PDF.");
  if (action === "pages" && extra === "1.png") return BOXES[file] ? send(200, asset(`${file}.png`), "image/png") : fail(404, "No page image.");
  if (action === "audit") return send(200, audit.filter((e) => e.invoiceId === id).map((e) => ({ ...e, invoiceId: undefined })));
  if (action === "breakable") return send(200, { error_types: id === "inv-0004" ? Object.keys(BREAKS) : [] });
  if (action === "runs" && post) {
    if (record.run?.status === "running") return fail(409, "A check is already running for this invoice.");
    return send(202, { run_id: startRun(record).id });
  }
  if (action === "break" && post) {
    const { error_type } = JSON.parse(raw);
    if (id !== "inv-0004" || !BREAKS[error_type]) return fail(422, "That error cannot be planted on this invoice.");
    const source = doc(BREAKS[error_type]);
    const copy = add({ ...source, id: `${id}-broken-${randomUUID().slice(0, 6)}`, asset: source.id }, { origin: "broken", created_at: new Date().toISOString() });
    const planted = assess(source).findings[0];
    copy.planted = { source_invoice_id: id, error_type, line_no: planted.line_no, overbilled: cents(units(planted.overbilled)) };
    // assess() looks up findings by document, so the copy keeps the source document id for that.
    copy.doc.assessAs = source.id;
    log(copy.doc.id, "error_planted", "demo", { source_invoice_id: id, error_type });
    return send(201, { invoice_id: copy.doc.id, run_id: startRun(copy).id });
  }
  return fail(404, "Not found.");
}

createServer((req, res) =>
  handle(req, res).catch((error) => {
    console.error(error);
    res.writeHead(500).end();
  }),
).listen(PORT, "127.0.0.1", () => console.log(`Fixture API on http://127.0.0.1:${PORT} (${PROVIDER} provider)`));
