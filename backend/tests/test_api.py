import io
import json
import shutil
import time
import zlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import openai
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from reportlab.pdfgen.canvas import Canvas

from overbilling import db, demo
from overbilling.api import documents
from overbilling.api.app import create_app
from overbilling.api.guard import MAX_FILE
from overbilling.pipeline import start_run
from overbilling.seed import seed
from overbilling.settings import Settings

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture(scope="module")
def uploads(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("uploads")


@pytest.fixture(scope="module")
def client(database_url: str, uploads: Path) -> Iterator[TestClient]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("API_TOKEN", "test-token")
        patch.setattr(demo, "UPLOADS", uploads)
        with TestClient(create_app(), base_url="http://localhost") as opened:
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


def test_health(client: TestClient) -> None:
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert health["provider"]["label"] == "scripted demo provider"
    assert health["dataset_version"] == "v1"


def test_an_invoice_from_the_queue_to_a_reviewed_dispute(client: TestClient) -> None:
    listed = client.get("/api/invoices", params={"limit": 2}).json()
    # the 70 held-out invoices and their suppliers are not in the queue
    assert listed["total"] == 110
    assert listed["counts"] == {"received": 110}
    assert len(listed["suppliers"]) == 10
    assert [row["id"] for row in listed["items"]] == ["INV-0001", "INV-0002"]

    started = client.post("/api/invoices/INV-0021/runs", headers=AUTH)
    assert started.status_code == 202
    run_id = started.json()["run_id"]
    run = finished(client, run_id)
    assert (run["status"], run["decision"]) == ("awaiting_review", "dispute")
    assert run["assessment"]["overbilled"] == "20.77"
    [finding] = run["assessment"]["findings"]
    assert (finding["error_type"], finding["line_no"]) == ("unauthorised_fee", 6)
    assert finding["quote"] in " ".join(run["clauses"][finding["clause_id"]]["text"].split())
    assert {rule["clause_id"] for rule in run["rules"]} <= run["clauses"].keys()
    assert run["cost_usd"] == "0.00000000"
    assert run["dispute_draft"]

    steps = client.get(f"/api/runs/{run_id}/trace").json()
    assert [s["seq"] for s in steps] == list(range(1, len(steps) + 1))
    assert run["latency_ms"] == sum(s["latency_ms"] for s in steps if s["model"] is None)

    detail = client.get("/api/invoices/INV-0021").json()
    assert detail["invoice"]["status"] == "needs_review"
    assert detail["invoice"]["overbilled"] == "20.77"
    assert detail["invoice"]["error_types"] == ["unauthorised_fee"]
    assert detail["run"]["id"] == run_id
    assert detail["order"]["id"] == detail["extracted"]["po_reference"]
    assert detail["deliveries"] and detail["planted"] is None
    assert {box["line_no"] for box in detail["line_boxes"]} == {
        line["line_no"] for line in detail["extracted"]["lines"]
    }
    for box in detail["line_boxes"]:
        assert 0 <= box["x0"] < box["x1"] <= 1 and 0 <= box["y0"] < box["y1"] <= 1
        assert 1 <= box["page"] <= detail["pages"]

    pdf = client.get("/api/invoices/INV-0021/pdf")
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")
    page = client.get("/api/invoices/INV-0021/pages/1.png")
    assert page.content.startswith(b"\x89PNG") and "max-age" in page.headers["cache-control"]
    for number in (0, detail["pages"] + 1):
        assert client.get(f"/api/invoices/INV-0021/pages/{number}.png").status_code == 404

    filtered = client.get(
        "/api/invoices",
        params={
            "decision": "dispute",
            "error_type": "unauthorised_fee",
            "supplier": detail["invoice"]["supplier"]["id"],
            "q": detail["invoice"]["invoice_number"].lower(),
        },
    ).json()
    assert [row["id"] for row in filtered["items"]] == ["INV-0021"]
    assert filtered["counts"] == {"needs_review": 1}
    none = client.get("/api/invoices", params={"status": "approved"}).json()
    assert (none["total"], none["items"], none["counts"]["received"]) == (0, [], 109)

    body = {"action": "approve", "reviewer": "R. Okafor", "comment": "Fee is not in the contract."}
    url = f"/api/runs/{run_id}/review"
    key = AUTH | {"Idempotency-Key": "k1"}
    assert client.post(url, json=body, headers=AUTH).status_code == 422
    reviewed = client.post(url, json=body, headers=key)
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["invoice"]["status"] == "disputed"
    assert reviewed.json()["run"]["status"] == "completed"
    assert reviewed.json()["run"]["review"]["reviewer"] == "R. Okafor"
    assert client.post(url, json=body, headers=key).json() == reviewed.json()
    for conflicting, sent_key in [(body | {"action": "reject"}, "k1"), (body, "k2")]:
        refused = client.post(url, json=conflicting, headers=AUTH | {"Idempotency-Key": sent_key})
        assert refused.status_code == 409
        assert refused.json()["detail"] == "This run already has a different review."

    events = [e["event"] for e in client.get("/api/invoices/INV-0021/audit").json()]
    assert events == [
        "run_started",
        "evidence_recorded",
        "recommendation",
        "review_received",
        "outcome_applied",
    ]


def test_conflicts_and_unknown_ids(client: TestClient, database_url: str) -> None:
    with ConnectionPool(database_url) as pool:
        running = start_run(pool, "INV-0004")
    busy = client.post("/api/invoices/INV-0004/runs", headers=AUTH)
    assert busy.status_code == 409
    early = client.post(
        f"/api/runs/{running}/review",
        json={"action": "approve", "reviewer": "x"},
        headers=AUTH | {"Idempotency-Key": "k"},
    )
    assert early.status_code == 409

    nobody = "00000000-0000-0000-0000-000000000000"
    for url in [
        "/api/invoices/INV-9999",
        "/api/invoices/INV-9999/pdf",
        "/api/invoices/INV-9999/audit",
        "/api/invoices/INV-9999/breakable",
        f"/api/runs/{nobody}",
        f"/api/runs/{nobody}/trace",
    ]:
        response = client.get(url)
        assert response.status_code == 404, url
        assert isinstance(response.json()["detail"], str)
    assert client.post("/api/invoices/INV-9999/runs", headers=AUTH).status_code == 404


@pytest.mark.parametrize(
    "url",
    [
        "/api/invoices/..%2F..%2Fetc%2Fpasswd",
        "/api/invoices/..%2F..%2F.env/pdf",
        "/api/invoices/INV.0001",
        "/api/invoices?limit=201",
        "/api/invoices?limit=0",
        "/api/invoices?offset=-1",
        "/api/invoices?status=paid",
        "/api/invoices?q=%00",
        "/api/runs/not-a-uuid",
    ],
)
def test_bad_ids_and_filters_are_refused(client: TestClient, url: str) -> None:
    response = client.get(url)
    assert response.status_code in (404, 422)
    assert isinstance(response.json()["detail"], str)


def test_posting_needs_the_token(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "test-token"}):
        response = client.post("/api/invoices/INV-0005/runs", headers=headers)
        assert response.status_code == 401
        assert response.json() == {"detail": "Missing or wrong API token."}
    elsewhere = client.get("/api/invoices", headers={"Host": "attacker.example"})
    assert elsewhere.status_code == 400

    monkeypatch.setenv("API_TOKEN", "")
    with TestClient(create_app(), base_url="http://localhost") as unset:
        response = unset.post("/api/invoices/INV-0005/runs", headers={"Authorization": "Bearer "})
        assert response.status_code == 503
        assert "API_TOKEN" in response.json()["detail"]
        assert unset.get("/api/invoices").status_code == 200
    assert client.get("/api/invoices/INV-0005").json()["run"] is None


def upload(client: TestClient, data: bytes, name: str = "invoice.pdf") -> Any:
    return client.post(
        "/api/invoices", files={"file": (name, data, "application/pdf")}, headers=AUTH
    )


def test_an_upload_is_checked_like_any_invoice(client: TestClient, uploads: Path) -> None:
    data = (Settings().data_dir / "invoices" / "INV-0021.pdf").read_bytes()

    first = upload(client, data, "../../etc/passwd")
    second = upload(client, data)

    assert (first.status_code, second.status_code) == (201, 201)
    first_id, second_id = first.json()["id"], second.json()["id"]
    assert first_id != second_id
    assert first.json()["origin"] == "upload"
    assert (uploads / f"{first_id}.pdf").read_bytes() == data
    run = finished(client, first.json()["run_id"])
    assert run["decision"] == "dispute"
    assert client.get(f"/api/invoices/{first_id}").json()["pages"] == 1


def pdf_of(pages: int) -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer)
    for _ in range(pages):
        canvas.drawString(50, 50, "page")
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def test_uploads_that_are_refused_leave_nothing(client: TestClient, uploads: Path) -> None:
    before = (len(list(uploads.iterdir())), client.get("/api/invoices").json()["total"])
    for data, status, words in [
        (b"GIF89a", 415, "not a PDF"),
        (b"%PDF-1.7 and then nothing", 422, "damaged"),
        (pdf_of(11), 422, "between 1 and 10 pages"),
        (b"%PDF" + b"0" * MAX_FILE, 413, "5 MB"),
        (b"%PDF" + b"0" * (2 * MAX_FILE), 413, "5 MB"),
    ]:
        response = upload(client, data)
        assert response.status_code == status, words
        assert words in response.json()["detail"]
    assert client.post("/api/invoices", headers=AUTH).status_code == 422
    assert (len(list(uploads.iterdir())), client.get("/api/invoices").json()["total"]) == before


def test_the_size_limit_holds_without_a_content_length(client: TestClient) -> None:
    sent: list[int] = []

    def chunks() -> Iterator[bytes]:
        for _ in range(100):
            sent.append(1)
            yield b"0" * (1024 * 1024)

    response = client.post(
        "/api/invoices",
        content=chunks(),
        headers=AUTH | {"Content-Type": "multipart/form-data; boundary=x"},
    )
    assert response.status_code == 413
    large = client.post("/api/invoices/INV-0005/break", content=b" " * 300_000, headers=AUTH)
    assert large.status_code == 413


def test_eval_reports_are_read_by_name_from_their_directory(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("EVALS_DIR", str(tmp_path))
    assert client.get("/api/evals").json() == []
    (tmp_path / "reports").mkdir()
    report = {
        "id": "agent-dev",
        "created_at": "2026-12-30T10:00:00Z",
        "commit": "abc1234",
        "variant": "agent",
        "provider": "scripted",
        "dataset": {"version": "v1", "split": "dev", "n": 110},
        "complete": True,
        "metrics": {"false_disputes": 0},
        "cases": [],
    }
    (tmp_path / "reports" / "agent-dev.json").write_text(json.dumps(report))
    (tmp_path / "reports" / "half-written.json").write_text("{")
    shutil.copy(tmp_path / "reports" / "agent-dev.json", tmp_path / "secret.json")

    [summary] = client.get("/api/evals").json()
    assert (summary["id"], summary["split"], summary["n"]) == ("agent-dev", "dev", 110)
    assert client.get("/api/evals/agent-dev").json()["cases"] == []
    for name in ("..%2Fsecret", "%2E%2E%2Fsecret", "secret", "half-written"):
        assert client.get(f"/api/evals/{name}").status_code == 404


def test_held_out_invoices_can_be_opened_but_are_not_queued_or_copied(client: TestClient) -> None:
    held_out = json.loads((Settings().data_dir / "invoices.json").read_text())
    invoice_id = next(i["id"] for i in held_out if i["split"] == "heldout")

    assert client.get(f"/api/invoices/{invoice_id}").status_code == 200
    listed = client.get("/api/invoices", params={"q": invoice_id}).json()
    assert (listed["total"], listed["items"], listed["counts"]) == (0, [], {})
    assert client.get(f"/api/invoices/{invoice_id}/breakable").json() == {"error_types": []}
    refused = client.post(
        f"/api/invoices/{invoice_id}/break", json={"error_type": "over_cap"}, headers=AUTH
    )
    assert refused.status_code == 409
    assert "Held-out" in refused.json()["detail"]


def test_replies_cannot_be_sniffed_or_cached_and_there_are_no_docs(client: TestClient) -> None:
    for response in (
        client.get("/api/invoices"),
        client.get("/api/invoices/INV-9999"),
        client.post("/api/invoices/INV-0005/runs"),
    ):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
    pdf = client.get("/api/invoices/INV-0001/pdf")
    assert pdf.headers["x-content-type-options"] == "nosniff"
    assert "max-age" in pdf.headers["cache-control"]
    for url in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(url).status_code == 404
    assert client.get("/api/invoices", headers={"Host": "testserver"}).status_code == 400


def raw_pdf(content: bytes) -> bytes:
    """A one-page PDF with this as its compressed page content."""
    stream = zlib.compress(content, 9)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    pdf, offsets = bytearray(b"%PDF-1.7\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(pdf)
    pdf += b"xref\n0 5\n0000000000 65535 f \n"
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    pdf += b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % table
    return bytes(pdf)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"0 0 m 500 500 l S\n" * 1_000_000, id="a million paths"),
        pytest.param(b" " * (190 * 1024 * 1024), id="decompression bomb"),
    ],
)
def test_a_pdf_that_costs_too_much_to_read_is_refused(
    client: TestClient, uploads: Path, content: bytes
) -> None:
    data = raw_pdf(content)
    assert len(data) < 250_000
    before = len(list(uploads.iterdir()))

    started = time.monotonic()
    response = upload(client, data)

    assert response.status_code == 422
    assert response.json() == {"detail": "The PDF is too complex or damaged."}
    assert time.monotonic() - started < 30
    assert len(list(uploads.iterdir())) == before


def test_an_upload_that_takes_too_long_to_read_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(documents, "CHECK_SECONDS", 0.01)
    response = upload(client, (Settings().data_dir / "invoices" / "INV-0001.pdf").read_bytes())
    assert response.status_code == 422
    assert response.json() == {"detail": "The PDF is too complex or damaged."}


def test_pages_render_while_checks_run(client: TestClient) -> None:
    """pdfium crashes the process if two threads are inside it at once."""
    invoices = [f"INV-00{n}" for n in ("31", "35", "36", "37", "38", "39")]
    runs = [client.post(f"/api/invoices/{i}/runs", headers=AUTH).json()["run_id"] for i in invoices]

    def render(invoice_id: str) -> int:
        return client.get(f"/api/invoices/{invoice_id}/pages/1.png").status_code

    with ThreadPoolExecutor(8) as threads:
        statuses = list(threads.map(render, invoices * 20))

    assert statuses == [200] * 120
    assert {finished(client, run)["status"] for run in runs} == {"awaiting_review"}


def test_a_stored_investigation_without_code_notes_still_reads(
    client: TestClient, database_url: str
) -> None:
    with ConnectionPool(database_url) as pool:
        run_id = start_run(pool, "INV-0041")
    stored = {"summary": "Looked.", "steps": [], "proposed_po": None, "stop_reason": "finished"}
    with psycopg.connect(database_url, autocommit=True) as conn:
        for investigation, notes in [(stored, []), (stored | {"code_notes": ["Checked."]}, None)]:
            conn.execute(
                "UPDATE runs SET investigation = %s WHERE id = %s",
                (json.dumps(investigation), run_id),
            )
            read = client.get(f"/api/runs/{run_id}").json()["investigation"]
            assert read["code_notes"] == (["Checked."] if notes is None else notes)


def test_uploads_and_test_copies_stop_at_the_limit(
    client: TestClient, database_url: str, uploads: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with psycopg.connect(database_url) as conn:
        row = conn.execute("SELECT count(*) FROM invoices WHERE origin <> 'dataset'").fetchone()
    assert row
    monkeypatch.setenv("MAX_STORED_COPIES", str(row[0]))
    before = len(list(uploads.iterdir()))

    refused = [
        upload(client, pdf_of(1)),
        client.post("/api/invoices/INV-0021/break", json={"error_type": "over_cap"}, headers=AUTH),
    ]

    for response in refused:
        assert response.status_code == 409
        assert "MAX_STORED_COPIES" in response.json()["detail"]
    assert len(list(uploads.iterdir())) == before


def test_a_refused_embedding_call_names_the_settings_and_nothing_else(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(texts: list[str]) -> list[list[float]]:
        raise openai.OpenAIError("Incorrect API key sk-placeholder; request was " + texts[0])

    conn.execute("UPDATE clauses SET embedding_model = 'another'")
    monkeypatch.setattr("overbilling.seed.embed", refuse)

    with pytest.raises(ValueError, match=r"OPENAI_API_KEY.*EMBEDDING_MODEL") as raised:
        seed(conn, Settings().data_dir)

    assert "sk-placeholder" not in str(raised.value)
    assert raised.value.__suppress_context__
