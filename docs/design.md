# Design

A supplier invoice is checked against the contract it was issued under. The language model reads
wording, plain code does the arithmetic, and a person decides.

## The pipeline

```mermaid
flowchart LR
    ingest --> match --> retrieve --> interpret --> calculate
    calculate -->|clean| decide
    calculate -->|finding or open question| investigate
    investigate -->|new order or clause accepted| match
    investigate --> decide
    decide --> draft --> review{{review: waits for a person}} --> finalise
```

It is a LangGraph graph with a Postgres checkpointer (`pipeline/graph.py`). An invoice that cannot be
read goes straight from ingest to decide.

| Step | Model | What happens |
|---|---|---|
| ingest | only if needed | A code parser reads the PDF text. If a field is missing or the totals disagree, the model reads it too, unless the parser found amounts it cannot place: then the invoice is left to a person. Every figure and reference in the model's answer must be printed on the page. |
| match | no | Supplier by normalised name, purchase order by normalised number. Nothing fuzzier. |
| retrieve | embeddings | Vector and full-text search per invoice line, fused by reciprocal rank and reranked. All clauses of the amendments in force are added whatever the search returns. |
| interpret | cheap, then strong | One call per clause turns its text into typed rules with a verbatim quote. |
| calculate | only for old rates | `engine.py` works out the allowed charge with `Decimal`. After a price finding, ended clauses for the item are read as well, to tell an expired rate from a wrong price. |
| investigate | strong | Only for exceptions. Up to six calls to read-only MCP tools, then a report. |
| decide | no | A finding means dispute, an open question means insufficient evidence, otherwise approve. |
| draft | cheap | The model writes an opening and a closing. Code writes everything with a figure in it. |
| review | no | `interrupt()`. Nothing here can pay an invoice. |

A clean invoice skips the investigation, the lapsed-price lookup and the letter. It is still checked
against its contract.

## What the model is not trusted with

- **A quote.** It must occur in the clause word for word, and the figures in a rule must occur in
  the quote (for the strong model, anywhere in the clause, for wordings that spell a number out).
  Otherwise the rule is dropped and an open question is raised.
- **Leaving something out.** Checking quotes catches invented terms, not omitted ones. A model that
  overlooks a discount clause would get an overbilled invoice approved. Each reading is therefore
  compared with a regular-expression reader. If that finds a definite term the model lacks or
  contradicts, the strong model is asked, and if they still differ the term is left open for the
  reviewer. The cost is that a wrong pattern can turn a correct reading into a question. The
  comparison only covers wording the patterns can read: a term both readers miss is not noticed.
- **Reading the page.** If the totals do not add up, a second reading by the model may correct a
  line the parser misread, but not the subtotal, tax or total. Two readings with different lines, or
  a page only the model could read, leave a question for the reviewer, so neither ends as approve.
- **Changing the outcome.** The investigator can propose another purchase order or more clauses.
  Code accepts an order only if the cited one is missing or lacks a billed item, the new one belongs
  to the same supplier, was delivered in time, fits better than every other, and the same goods have
  not been billed for the same total before. The invoice is then recalculated in full against that
  order, so findings can change; the screen says so and asks the reviewer to confirm the order.
  Without an accepted order, an investigation can add findings but not remove one. The model's
  summary is shown apart from the notes written by code.
- **Reading other suppliers.** The MCP server is started for one supplier. The id comes from its
  environment, not from a tool argument, and it connects as a database role that can only read the
  record tables.

## Amendments and dates

Each rule fills a slot: the price of one SKU, the cap of one SKU, the discount, one named surcharge,
freight, or the no-other-charges clause. The documents in force on the invoice date compete for a
slot and the highest amendment number wins. When a temporary amendment lapses, the base term is
back without any special handling. Two different values at the same level are a conflict for a
person to settle. Lapsed and replaced prices are only used to name an error "expired rate"; they
never set the allowed price.

## Amounts

Corrections to a line are applied in a fixed order: stated arithmetic, price, quantity, cap. Each
starts from what the last one left, so they add up and nothing is counted twice. Discount and
free-freight thresholds are tested against the goods actually owed, because an overcharge can push
an invoice over a threshold it should not have reached. Charging too little on one line does not
offset charging too much on another.

Findings are stated before the contract discount. When a price finding and a discount meet, the
invoice total can be lower than the sum of its findings; the total is the amount to claim.

## Applying a review once

1. `submit_review` takes an advisory lock for the run and inserts into `reviews`, whose primary key
   is the run id. A second, different review is refused; the same one again is a no-op.
2. The graph is resumed. `finalise` sets `applied_at` where it is still null, the invoice status and
   the audit entry in one transaction.
3. On startup `recover()` resumes reviews that have no `applied_at` and runs left `running`.

LangGraph may run a node again after a crash, so the guarantee comes from step 2 and not from the
graph. The tests kill the process between these steps and send competing reviews in parallel.

A check belongs to the provider it was started with. If a key is added or removed while a check is
still running, it fails and has to be started again, so scripted output is never labelled as a
model's and a restart does not spend money on old work.

## Data and evaluation

The dataset is synthetic: 180 invoices from 16 invented suppliers, with contracts, amendments,
orders, deliveries and earlier invoices. The generator plants errors and records them without using
the engine, so the truth is independent of the code it grades.

The held-out split (70 invoices) has its own suppliers, contract wordings and invoice layouts. The
parsers, patterns and prompts were written against the development split only.

Three checkers are compared: rules only, one large prompt, and the pipeline. The rules-only baseline
uses the same engine, the same records, the same rule for finding the right purchase order and every
clause of the contract. What is left to compare is mostly how the contract is read: regular
expressions against a model. The pipeline can also ask the model to read a page the parser cannot.
Offline, the pipeline's stand-in model is that same regular-expression reader, so its scores show
that the pipeline works and nothing more. Metric definitions are in
[evals/README.md](../evals/README.md).

On the held-out split the parser cannot place the amounts on any page, so every invoice stops at
ingest and no later step is tested there. See the results in the [README](../README.md#results).

## Decisions

| Decision | Reason | Price |
|---|---|---|
| Code decides, not the model | The rule can be stated in one line and tested | A case the code has no rule for ends as a question |
| One model call per clause | Short prompts, quotes easy to check, cached across invoices | More calls on the first invoice of a supplier |
| Feature-based reranker instead of a model | Free. With the offline embeddings it lifts recall at 1 on the development split from 406 to 437 of 524 clauses; at 6, the setting used, it changes nothing | Ignores paraphrase |
| MCP contract search uses words only | The tool process gets no API key | Weaker on paraphrase; the main search already ran with vectors |
| The person sees every invoice, also clean ones | No automatic approval of money | More clicks |
| No LLM judge | Every measured property can be checked by code | Letter tone is not measured |
| Schema applied once, no migrations | One developer, one version | Schema changes need `docker compose down -v` |
