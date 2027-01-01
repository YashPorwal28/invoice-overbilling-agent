# Invoice overbilling checker

Suppliers sometimes charge more than the contract allows: last year's price, a volume tier that was
not applied, a fee nobody agreed to. An accounts-payable analyst has to find the wrong line, find
the clause that proves it, work out the difference and write to the supplier.

This program does that work up to the decision. It reads the invoice PDF, finds the contract terms
in force on the invoice date, recalculates the charge, shows the clause and the sum, drafts the
dispute, and waits for a person. It cannot pay anything.

All suppliers, contracts and invoices in this repository are synthetic.

![Review screen](docs/screenshots/review-dispute.png)

## How it works

```mermaid
flowchart LR
    pdf[Invoice PDF] --> ingest
    subgraph graph [LangGraph, state kept in Postgres]
        ingest --> match --> retrieve --> interpret --> calculate
        calculate -->|clean| decide
        calculate -->|exception| investigate --> decide
        decide --> draft --> review{{waits for a person}}
    end
    contracts[(Contract clauses<br/>pgvector + full text)] --> retrieve
    investigate <-->|read-only MCP tools| records[(Orders, deliveries,<br/>past invoices)]
    review --> log[(Audit log)]
```

The language model turns clause wording into typed rules and looks into exceptions. Arithmetic, the
choice between an amendment and the base contract, and the final recommendation are plain Python.
[docs/design.md](docs/design.md) explains why and what it costs.

## Run it

You need Docker. No API key is required.

```
cp .env.example .env
docker compose up --build
```

Open http://localhost:3101. The first start loads the data and checks 30 invoices, so the queue has
something in it.

Without a key the app uses a **scripted demo provider**: regular expressions stand in for the
language model. It shows the workflow and says nothing about how well a model would do. The UI, the
API and every report say so.

To use OpenAI, put `OPENAI_API_KEY` in `.env` and start again. The next start embeds the 357
contract clauses, a small paid call. No paid model has been run yet. Model names are settings too.
Prices come from `config/prices.yaml`, and a model without a price there is refused, because the
cost cap could not see it.

If you change `db/schema.sql`, run `docker compose down -v` first: there are no migrations.

### Try this

1. Open an invoice recommended for dispute, click a finding, and compare the outlined line with the
   highlighted clause.
2. Open an approved one, choose an error under "Break this invoice", and see whether the check finds
   what was planted.
3. Accept, edit or reject, then read the audit history and the steps page.

## Results

The full runs are from 31 December 2026 on dataset v1 (synthetic), made before the code was committed.
Every figure comes from a file in [evals/reports](evals/reports).

| Checker | Split | Invoices | Right decision | Overbilled invoices found | False disputes | Wrongly approved |
|---|---|---|---|---|---|---|
| Rules only | development | 110 | 110 (100%) | 59 of 59 | 0 | USD 0 |
| Rules only | held-out | 70 | 6 (8.6%, 95% interval 4.0 to 17.5%) | 0 of 39 | 0 | USD 0 |
| Single prompt, OpenAI | development, first 10 only | 10 | 10 | 7 of 7 | 0 | USD 0 |
| Agent, OpenAI | development, first 10 only | 10 | 5 | 5 of 7 | 0 | USD 0 |

**With a real model the agent does worse than one plain prompt.** On 1 January 2027 both checked the
same 10 invoices. The agent held all 3 correct invoices and 2 overbilled ones for lack of evidence,
and called one wrong price an unauthorised fee. The cause has not been found yet. Ten invoices are
too few for a rate, and there is no full run with a model. The agent's 10 cost USD 0.19. The single
prompt's recorded cost is too low, because some answers came from the cache.

**The held-out result is a failure, and it is the one that counts.** The rules were written against
the development split, so 100% there only shows that they fit it. The held-out invoices use page
layouts the parser has never seen, and it could read none of the 70. It answered "not enough
evidence" every time: no money was wrongly approved, no overcharge was found, and all 25 correct
invoices were held back. The 6 right answers are ambiguous invoices, for which that is always the
right answer.

The agent has the same problem today. It asks the model to read a page only when the parser has no
objection to it, and the parser objects to all 70, so no model is called on the held-out split. Its
contract reading is never reached there either, so nothing is known about how it copes with new
clause wording. The cause was found by running the held-out split, so it has been left as it is:
changing the reading step now and quoting the same split afterwards would not be a fair test. The
next version needs a fallback to the model for unknown layouts and a new held-out split.

With the scripted demo provider the agent makes the same decisions as the rules on both splits. That
checks the pipeline and is not a model result.

For full runs with a model, with a key in `.env` and a seeded database:

```
cd backend
uv run overbilling eval --variant single_prompt --split dev --max-cost-usd 8
uv run overbilling eval --variant single_prompt --split heldout --max-cost-usd 8
uv run overbilling eval --variant agent --split dev --max-cost-usd 8
uv run overbilling eval --variant agent --split heldout --max-cost-usd 8
```

Add `--estimate` to price a run first without paid calls. On the development split it gives USD 5.06
for the agent and USD 4.70 for the single prompt, before a 1.5x margin.

The rules-only rows come from `--variant baseline`. CI runs the development split and
`overbilling gate`, which fails the build if a report falls below `evals/thresholds.yaml`.

## Limits

- The data is synthetic, and one generator made both splits. Nothing here shows how the program does
  on real invoices or contracts.
- A language model has checked only 10 development invoices, and the agent got 5 of them wrong.
- New invoice layouts are not read, as described above. PDFs need a text layer; there is no OCR.
- Quote checks stop invented contract terms. A term that both the model and the pattern reader miss
  goes unnoticed and can lead to a wrong approval.
- Prompt injection is limited, not solved. Document text cannot set the decision, an amount or the
  tools' supplier, but it can mislead a model's reading or its summary. The held-out split says
  nothing about this, because no page was read.
- There are no user accounts. One shared token protects changes, the web app adds it for anyone who
  can reach it, and reads need no token. Ports are bound to 127.0.0.1. Keep it there, or put a login
  in front.
- The MCP server filters by supplier in its queries. The database role can read every supplier's
  records.
- A currency is read but never converted. There are no database migrations.

## Development

```
docker compose up -d db
cd backend
uv sync
uv run overbilling seed
uv run pytest
uv run ruff check . && uv run mypy src
uv run uvicorn overbilling.api.app:app --port 8101

cd frontend
npm ci
API_TOKEN=changeme npm run dev
```

| Folder | Holds |
|---|---|
| `backend/src/overbilling/engine.py` | what an invoice should have cost |
| `backend/src/overbilling/pipeline/` | the graph, its steps, reviews and recovery |
| `backend/src/overbilling/invoice_pdf.py`, `clause_patterns.py` | reading without a model |
| `backend/src/overbilling/evals/` | the three checkers, metrics and the CI gate |
| `backend/src/overbilling/datagen/` | the dataset generator |
| `data/v1/` | the generated dataset and its ground truth |
| `frontend/` | Next.js app |
