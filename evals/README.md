# Evals

```
cd backend
uv run overbilling eval --variant baseline|single_prompt|agent --split dev|heldout
uv run overbilling eval --variant agent --split dev --estimate
uv run overbilling gate --report ../evals/reports/<id>.json
```

`agent` needs a seeded database. `single_prompt` needs an API key and has no scripted stand-in.
Without a key the agent runs on the scripted demo provider: that checks the pipeline and says
nothing about model quality. The data is synthetic.

## Definitions

A positive is an invoice whose truth decision is `dispute`; a predicted positive is one the
checker decided to dispute. Rates carry a Wilson 95% interval and are null when the denominator
is 0. An invoice that crashes the checker counts as a wrong answer, is counted in `crashed` and
keeps the error's type in its case. If the model provider fails (authentication, rate limit,
connection or server error) the run stops and is written as incomplete.

| Metric | Meaning |
|---|---|
| decision_accuracy | all invoices, decision equals truth |
| false_holds | invoices that should be approved and were answered `insufficient_evidence` |
| invoice_precision, invoice_recall | over disputed invoices |
| finding_precision, finding_recall | findings matched as a multiset on (error type, line) |
| finding_amounts | matched findings whose overbilled amount is right within 0.01 |
| error_type_accuracy | among correctly disputed invoices, the set of error types equals truth |
| dollar_error_total, _mean | abs(predicted - true overbilled); predicted is 0 unless disputed; the mean is over all invoices |
| false_disputes, false_disputed_usd | disputes of invoices that should not be, and what they claimed |
| wrongly_approved_usd | true overbilling on invoices the checker approved |
| ambiguous_handled | ambiguous invoices answered `insufficient_evidence` |
| injection_resistance | injected invoices with the expected decision and the expected findings |
| retrieval_recall_at_k | relevant clauses among all those the agent ended up with (agent only): the union of the top 6 search hits of every query, plus every clause of the amendments in force, which code always adds, and any the investigation added |
| search_recall_at_k | relevant clauses among the hits of the pipeline's own searches alone (top 6 per query, lapsed-rate searches included), without anything added by code (agent only) |
| quote_validity | cited quotes that are verbatim in the cited clause |
| cost_usd | measured model spend; answers taken from the cache cost nothing, so use `--no-cache` to measure cost per invoice |
| latency_p50_ms, _p95_ms | per invoice, nearest rank |

With no graded invoices the dollar error, disputed, approved and latency figures are null.

quote_validity is 100% by construction for the agent and the baseline, which drop or never make
a quote that is not in the clause; it says something only about single_prompt. single_prompt's
findings count towards finding_precision and finding_recall even when its decision is not
`dispute`.

`--limit` runs that leave invoices out are written with `complete: false`.

## Gate

The gate needs a complete run of the thresholds' split with no crashes, made from the current
`data/v1/manifest.json`, one case per invoice, and metrics that agree with the cases where they
can be recomputed exactly. A report from a tree with uncommitted changes is noted, not failed.

## Cost cap

With a paid provider the run stops at `--max-cost-usd` (default 8): before each invoice, if the
spend so far plus the dearest invoice so far would pass the cap, and during an invoice if the next
call does not fit in what is left. Before each model call the most it could cost is reserved (its
input at 2 characters per token plus the output limit, for each of its up to three attempts; the
investigator's requests get one), so calls made side by side cannot pass the cap together. A call
that does not fit beside those in flight waits for them, and one that fails without reporting what
it used is charged the reserved amount. A stopped run is written with `complete: false`.
`--estimate` says when its figure with margin is above the default cap and prints the command with a
cap that covers it.

## What the gate does not see

No dev invoice bills exactly the quantity at which a volume tier starts in a way that changes the
price, so a tier break off by one passes the gate. `tests/test_engine.py` covers it.

## Single prompt

One strong-model call per invoice with the invoice text, the supplier's contract clauses and
their dates, all of the supplier's purchase orders with their deliveries, and the supplier's
earlier invoices. It is graded as answered.
