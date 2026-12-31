# Data

All of it is synthetic. The suppliers, buyer, addresses, contracts, orders, deliveries and
invoices in `v1/` are invented and produced by `backend/src/overbilling/datagen/`.

Rebuild from `backend/`:

    uv run python -m overbilling.datagen.build --out ../data/v1 --seed 20261

The same seed and locked dependencies give identical files; `v1/manifest.json` records their
hashes. `v1/truth/` holds the expected results and is read only by evaluations and tests. The
held-out split has its own suppliers, contract wordings and invoice layouts and is not for
tuning.
