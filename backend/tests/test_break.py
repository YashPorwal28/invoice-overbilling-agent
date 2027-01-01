import json
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from overbilling import db, demo
from overbilling.api.app import create_app
from overbilling.invoice_pdf import read_invoice
from overbilling.models import ErrorType
from overbilling.seed import seed
from overbilling.settings import Settings

AUTH = {"Authorization": "Bearer test-token"}
# a checked invoice on which every error but over_cap can be planted
SOURCE = "INV-0038"
# clean, with a capped item billed at its cap
CAPPED = "INV-0019"


@pytest.fixture(scope="module")
def client(database_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("API_TOKEN", "test-token")
        patch.setattr(demo, "UPLOADS", tmp_path_factory.mktemp("uploads"))
        with TestClient(create_app(), base_url="http://localhost", headers=AUTH) as opened:
            yield opened
    # other test modules expect the dataset as seeded
    with psycopg.connect(database_url, autocommit=True) as conn:
        db.drop_schema(conn)
        db.apply_schema(conn)
        seed(conn, Settings().data_dir)


def finished(client: TestClient, run_id: str) -> dict[str, Any]:
    for _ in range(600):
        run: dict[str, Any] = client.get(f"/api/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish")


def checked(client: TestClient, invoice_id: str) -> dict[str, Any]:
    response = client.post(f"/api/invoices/{invoice_id}/runs")
    assert response.status_code == 202, response.text
    return finished(client, response.json()["run_id"])


@pytest.fixture(scope="module")
def sources(client: TestClient, database_url: str) -> Iterator[None]:
    assert client.get(f"/api/invoices/{SOURCE}/breakable").json() == {"error_types": []}
    assert checked(client, SOURCE)["decision"] == "approve"
    # no dataset order delivers more than its cap allows, so one is made to
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(
            """
            INSERT INTO deliveries (id, purchase_order_id, delivered_on, lines)
            SELECT 'DEL-EXTRA', extracted->>'po_reference', (extracted->>'invoice_date')::date,
                   '[{"sku": "FO-DISP-FS", "quantity": "5"}]'
            FROM (SELECT %s::jsonb AS extracted) read
            """,
            (json.dumps(_extracted(CAPPED)),),
        )
    assert checked(client, CAPPED)["decision"] == "approve"
    yield


def _extracted(invoice_id: str) -> dict[str, Any]:
    parsed = read_invoice(Settings().data_dir / "invoices" / f"{invoice_id}.pdf")
    assert parsed.invoice
    return parsed.invoice.model_dump(mode="json")


@pytest.mark.parametrize("error_type", list(ErrorType))
def test_the_check_finds_exactly_what_was_planted(
    client: TestClient, sources: None, error_type: ErrorType
) -> None:
    source = CAPPED if error_type is ErrorType.OVER_CAP else SOURCE
    assert error_type in client.get(f"/api/invoices/{source}/breakable").json()["error_types"]

    response = client.post(f"/api/invoices/{source}/break", json={"error_type": error_type})
    assert response.status_code == 201, response.text
    copy = response.json()
    run = finished(client, copy["run_id"])
    detail = client.get(f"/api/invoices/{copy['invoice_id']}").json()
    planted = detail["planted"]

    assert run["decision"] == "dispute"
    assert planted["source_invoice_id"] == source
    assert planted["error_type"] == error_type
    assert [
        (f["error_type"], f["line_no"], Decimal(f["overbilled"]))
        for f in run["assessment"]["findings"]
    ] == [(error_type, planted["line_no"], Decimal(planted["overbilled"]))]
    assert detail["invoice"]["origin"] == "broken"

    number = detail["extracted"]["invoice_number"]
    original = client.get(f"/api/invoices/{source}").json()["extracted"]["invoice_number"]
    assert number != original
    if error_type is not ErrorType.DUPLICATE_INVOICE:
        booked = client.get(f"/api/invoices/{copy['invoice_id']}/audit").json()
        assert booked[0]["event"] == "test_copy_created"
        assert error_type not in json.dumps(booked[0]["payload"])


def test_over_cap_states_the_excess_over_the_cap(client: TestClient, sources: None) -> None:
    copy = client.post(f"/api/invoices/{CAPPED}/break", json={"error_type": "over_cap"}).json()
    # 43 dispensers at 18.50 is 795.50 against a cap of 703.00
    run = finished(client, copy["run_id"])
    [finding] = run["assessment"]["findings"]
    assert (finding["billed"], finding["expected"], finding["overbilled"]) == (
        "795.50",
        "703.00",
        "92.50",
    )


def test_what_cannot_be_broken(client: TestClient, sources: None) -> None:
    copy = client.post(f"/api/invoices/{SOURCE}/break", json={"error_type": "unauthorised_fee"})
    copy_id = copy.json()["invoice_id"]
    finished(client, copy.json()["run_id"])

    again = client.post(f"/api/invoices/{copy_id}/break", json={"error_type": "arithmetic_error"})
    assert again.status_code == 409
    assert "test copy" in again.json()["detail"]
    assert client.get(f"/api/invoices/{copy_id}/breakable").json() == {"error_types": []}

    unchecked = client.post("/api/invoices/INV-0002/break", json={"error_type": "over_cap"})
    assert unchecked.status_code == 409
    missing = client.post("/api/invoices/INV-9999/break", json={"error_type": "over_cap"})
    assert missing.status_code == 404
    impossible = client.post(f"/api/invoices/{SOURCE}/break", json={"error_type": "over_cap"})
    assert impossible.status_code == 422
    assert impossible.json() == {"detail": "The terms of this invoice allow no over cap."}


def test_demo_checks_run_once_and_never_with_a_paid_model(
    client: TestClient, database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with ConnectionPool(database_url) as pool:
        with monkeypatch.context() as patch:
            patch.setenv("OPENAI_API_KEY", "not-a-key")
            assert demo.check_some(pool, 3) == 0
        first = demo.check_some(pool, 3)
        assert demo.check_some(pool, 3) == 0
    statuses = [
        client.get(f"/api/invoices/{i}").json()["invoice"]["status"]
        for i in ("INV-0001", "INV-0002", "INV-0003")
    ]
    assert first == 3
    assert statuses == ["needs_review"] * 3
