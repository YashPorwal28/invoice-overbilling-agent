"""The committed dataset as files. Only the evals read ground truth."""

import hashlib
import json
from collections import defaultdict
from functools import cache
from pathlib import Path

from overbilling.contract_pdf import ContractDocument, read_clauses
from overbilling.models import (
    Clause,
    Delivery,
    GroundTruth,
    PastInvoice,
    PurchaseOrder,
)


class Dataset:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        records = json.loads((data_dir / "records.json").read_text())
        manifest = (data_dir / "manifest.json").read_bytes()
        self.version: str = json.loads(manifest)["version"]
        # the manifest lists the hash of every data file
        self.manifest_sha256 = hashlib.sha256(manifest).hexdigest()
        self.suppliers: dict[str, str] = {s["id"]: s["name"] for s in records["suppliers"]}
        self.orders = [PurchaseOrder.model_validate(x) for x in records["purchase_orders"]]
        self.deliveries = [Delivery.model_validate(x) for x in records["deliveries"]]
        self.past_invoices = [PastInvoice.model_validate(x) for x in records["past_invoices"]]
        self.documents = {
            d["id"]: ContractDocument.model_validate(d) for d in records["contract_documents"]
        }
        self.document_clauses = cache(self._read_document)

    def _read_document(self, document_id: str) -> list[Clause]:
        document = self.documents[document_id]
        return read_clauses(self.data_dir / document.pdf, document)

    def supplier_clauses(self, supplier_id: str | None) -> list[Clause]:
        by_supplier: defaultdict[str, list[str]] = defaultdict(list)
        for document in self.documents.values():
            by_supplier[document.supplier_id].append(document.id)
        return [
            clause
            for document_id in by_supplier.get(supplier_id or "", [])
            for clause in self.document_clauses(document_id)
        ]

    def clause(self, clause_id: str) -> Clause | None:
        document_id = clause_id.partition("#")[0]
        if document_id not in self.documents:
            return None
        return next((c for c in self.document_clauses(document_id) if c.id == clause_id), None)

    def invoices(self, split: str) -> list[tuple[str, Path]]:
        listed = json.loads((self.data_dir / "invoices.json").read_text())
        return [(x["id"], self.data_dir / x["pdf"]) for x in listed if x["split"] == split]

    def truth(self, split: str) -> list[GroundTruth]:
        entries = json.loads((self.data_dir / "truth" / f"{split}.json").read_text())
        return [GroundTruth.model_validate(entry) for entry in entries]
