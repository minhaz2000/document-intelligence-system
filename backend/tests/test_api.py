"""Every REST endpoint, end to end: upload -> worker (rules, no network) -> read, correct, reprocess."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.ingestion import IngestionOptions
from app.main import API_PREFIX, create_app
from app.pipeline import DocumentProcessor
from app.worker import Worker
from tests.factories import INVOICE_LINES, make_text_pdf, make_xlsx

API = API_PREFIX


class Api:
    """Test client plus a worker that shares the app's database and storage."""

    def __init__(self, app: FastAPI, client: TestClient, settings: Settings) -> None:
        self.client = client
        state = app.state
        processor = DocumentProcessor(settings, state.session_factory, storage=state.file_storage, ingestion_options=IngestionOptions(ocr=None))
        self.worker = Worker(state.queue, processor, state.session_factory, worker_id="test")

    def upload(self, *files: tuple[str, bytes]) -> dict:
        response = self.client.post(f"{API}/documents", files=[("files", (name, content)) for name, content in files])
        assert response.status_code == 202, response.text
        return response.json()

    def process(self, *files: tuple[str, bytes]) -> list[str]:
        """Upload, run the worker until idle, return the document ids."""
        ids = [item["document_id"] for item in self.upload(*files)["items"]]
        self.worker.run_until_idle()
        return ids


@pytest.fixture
def api(settings: Settings) -> Iterator[Api]:
    app = create_app(settings)
    with TestClient(app) as client:
        yield Api(app, client, settings)


def _pdf(tmp_path: Path, lines: list[str] = INVOICE_LINES, name: str = "inv.pdf") -> bytes:
    return make_text_pdf(tmp_path / name, [lines]).read_bytes()


def _replace(old: str, new: str) -> list[str]:
    return [line.replace(old, new) for line in INVOICE_LINES]


# --- upload ---------------------------------------------------------------------------------------


def test_upload_multiple_files_reports_each(tmp_path: Path, settings: Settings) -> None:
    small_limit = settings.model_copy(update={"max_file_size_mb": 1})
    with TestClient(create_app(small_limit)) as client:
        response = client.post(
            f"{API}/documents",
            files=[
                ("files", ("inv.pdf", _pdf(tmp_path))),
                ("files", ("rows.csv", b"Invoice No,Total\nA-1,10.00\n")),
                ("files", ("fake.png", _pdf(tmp_path, name="fake.pdf"))),
                ("files", ("tool.exe", b"MZ\x90\x00")),
                ("files", ("empty.pdf", b"")),
                ("files", ("huge.pdf", b"%PDF-1.4\n" + b"0" * (1024 * 1024 + 1))),
            ],
        )
    assert response.status_code == 202
    body = response.json()
    statuses = [(item["filename"], item["status"], (item["error"] or {}).get("code")) for item in body["items"]]
    assert statuses == [
        ("inv.pdf", "QUEUED", None),
        ("rows.csv", "QUEUED", None),
        ("fake.png", "FAILED", "FILE_TYPE_MISMATCH"),
        ("tool.exe", "FAILED", "UNSUPPORTED_FILE_TYPE"),
        ("empty.pdf", "REJECTED", "EMPTY_FILE"),
        ("huge.pdf", "REJECTED", "FILE_TOO_LARGE"),
    ]
    assert (body["queued"], body["failed"], body["rejected"]) == (2, 2, 2)
    assert all(item["job_id"] for item in body["items"][:2])


def test_upload_rejected_type_is_a_failed_document(api: Api, tmp_path: Path) -> None:
    body = api.upload(("fake.png", _pdf(tmp_path)))
    [item] = body["items"]
    document = api.client.get(f"{API}/documents/{item['document_id']}").json()
    assert document["status"] == "FAILED" and "extension '.png'" in document["error_message"]
    assert document["latest_job"] is None
    history = api.client.get(f"{API}/documents/{item['document_id']}/history").json()
    assert [e["event_type"] for e in history["events"]] == ["upload_rejected"]


def test_upload_with_nothing_accepted_is_an_error(api: Api) -> None:
    response = api.client.post(f"{API}/documents", files=[("files", ("empty.pdf", b""))])
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "NO_FILES_ACCEPTED" and error["details"][0]["error"]["code"] == "EMPTY_FILE"


def test_upload_without_files_is_validation_error(api: Api) -> None:
    response = api.client.post(f"{API}/documents")
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"


# --- read endpoints -------------------------------------------------------------------------------


def test_document_detail_results_text_history(api: Api, tmp_path: Path) -> None:
    [doc_id] = api.process(("inv.pdf", _pdf(tmp_path)))

    document = api.client.get(f"{API}/documents/{doc_id}").json()
    assert document["status"] == "COMPLETED" and document["progress"] == 1.0
    assert document["file_type"] == "pdf" and document["invoice_count"] == 1 and document["page_count"] == 1
    assert document["latest_job"]["status"] == "SUCCEEDED"

    results = api.client.get(f"{API}/documents/{doc_id}/results").json()
    [invoice] = results["invoices"]
    assert invoice["invoice_number"] == "INV-2024-0042" and invoice["total"] == "247.50"
    assert invoice["invoice_date"] == "2024-03-15" and invoice["currency"] == "USD"
    assert invoice["extraction_method"] == "rules" and invoice["source_ref"] == "pages 1-1"
    assert [item["amount"] for item in invoice["line_items"]] == ["125.00", "100.00"]
    assert results["document_issues"] == []

    text = api.client.get(f"{API}/documents/{doc_id}/text").json()
    assert text["total_pages"] == 1 and text["pages"][0]["method"] == "text"
    assert "INV-2024-0042" in text["pages"][0]["text"]

    history = api.client.get(f"{API}/documents/{doc_id}/history").json()
    types = [event["event_type"] for event in history["events"]]
    assert types[0] == "uploaded" and "invoice_extracted" in types and types[-1] == "job_succeeded"


def test_text_is_paginated(api: Api, tmp_path: Path) -> None:
    content = make_text_pdf(tmp_path / "three.pdf", [INVOICE_LINES] * 3, with_table=False).read_bytes()
    [doc_id] = api.process(("three.pdf", content))
    window = api.client.get(f"{API}/documents/{doc_id}/text", params={"offset": 1, "limit": 1}).json()
    assert window["total_pages"] == 3 and [p["page_number"] for p in window["pages"]] == [2]


def test_planted_error_shows_issues_and_review_flag(api: Api, tmp_path: Path) -> None:
    [doc_id] = api.process(("bad.pdf", _pdf(tmp_path, _replace("Total: 247.50", "Total: 300.00"))))
    results = api.client.get(f"{API}/documents/{doc_id}/results").json()
    assert results["needs_review"] is True
    issue = next(i for i in results["invoices"][0]["issues"] if i["code"] == "TOTAL_MISMATCH")
    assert (issue["severity"], issue["expected"], issue["actual"]) == ("error", "247.50", "300.00")


def test_unknown_ids_return_404(api: Api) -> None:
    for method, path in [
        ("get", "/documents/nope"), ("get", "/documents/nope/results"), ("get", "/documents/nope/text"),
        ("get", "/documents/nope/history"), ("post", "/documents/nope/reprocess"), ("get", "/jobs/nope"),
        ("get", "/invoices/nope"),
    ]:
        response = api.client.request(method, f"{API}{path}")
        assert response.status_code == 404 and response.json()["error"]["code"] == "NOT_FOUND", path
    response = api.client.patch(f"{API}/invoices/nope", json={"total": "1.00"})
    assert response.status_code == 404


# --- list + filters -------------------------------------------------------------------------------


def test_list_filters_and_pagination(api: Api, tmp_path: Path) -> None:
    good, bad = api.process(
        ("good.pdf", _pdf(tmp_path)),
        ("bad.pdf", _pdf(tmp_path, _replace("Total: 247.50", "Total: 300.00"), "bad.pdf")),
    )
    rows = [["Invoice No", "Date", "Supplier", "Total", "Currency"], ["S-1", "2025-06-01", "Beta Supplies", 5000, "EUR"]]
    [sheet] = api.process(("book.xlsx", make_xlsx(tmp_path / "book.xlsx", {"Jan": rows}).read_bytes()))
    api.upload(("fake.png", _pdf(tmp_path, name="f.pdf")))

    def ids(**params: object) -> list[str]:
        response = api.client.get(f"{API}/documents", params=params)
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["items"]]

    assert len(ids()) == 4
    assert set(ids(status="COMPLETED")) == {good, bad, sheet}
    assert len(ids(status="FAILED")) == 1
    assert ids(needs_review=True) == [bad]
    assert ids(file_type="xlsx") == [sheet]
    assert set(ids(supplier="acme trading limited")) == {good, bad}
    assert ids(supplier="beta") == [sheet]
    assert ids(date_from="2025-01-01") == [sheet]
    assert set(ids(date_to="2024-12-31")) == {good, bad}
    assert ids(amount_min="1000") == [sheet]
    assert ids(amount_min="250", amount_max="400") == [bad]

    page = api.client.get(f"{API}/documents", params={"page": 2, "page_size": 3}).json()
    assert page["total"] == 4 and len(page["items"]) == 1 and page["page"] == 2
    assert api.client.get(f"{API}/documents", params={"status": "BOGUS"}).status_code == 422


# --- jobs and reprocessing ------------------------------------------------------------------------


def test_job_status_endpoint(api: Api, tmp_path: Path) -> None:
    [item] = api.upload(("inv.pdf", _pdf(tmp_path)))["items"]
    job = api.client.get(f"{API}/jobs/{item['job_id']}").json()
    assert job["status"] == "QUEUED" and job["attempts"] == 0 and job["document_id"] == item["document_id"]
    api.worker.run_until_idle()
    job = api.client.get(f"{API}/jobs/{item['job_id']}").json()
    assert job["status"] == "SUCCEEDED" and job["progress"] == 1.0 and job["attempts"] == 1


def test_reprocess_queues_a_new_job_and_conflicts_while_active(api: Api, tmp_path: Path) -> None:
    [doc_id] = api.process(("inv.pdf", _pdf(tmp_path)))
    response = api.client.post(f"{API}/documents/{doc_id}/reprocess")
    assert response.status_code == 202 and response.json()["status"] == "QUEUED"
    assert api.client.post(f"{API}/documents/{doc_id}/reprocess").status_code == 409
    api.worker.run_until_idle()
    document = api.client.get(f"{API}/documents/{doc_id}").json()
    assert document["status"] == "COMPLETED" and document["latest_job"]["id"] == response.json()["job_id"]
    assert document["latest_job"]["kind"] == "reprocess_document"


def test_reprocess_failed_requeues_every_failed_document(api: Api, tmp_path: Path) -> None:
    broken_ids = api.process(("a.pdf", b"%PDF-1.4\n broken"), ("b.pdf", b"%PDF-1.4\n also broken"))
    [ok] = api.process(("inv.pdf", _pdf(tmp_path)))
    assert all(api.client.get(f"{API}/documents/{d}").json()["status"] == "FAILED" for d in broken_ids)

    body = api.client.post(f"{API}/jobs/reprocess-failed").json()
    assert body["count"] == 2 and {item["document_id"] for item in body["items"]} == set(broken_ids)
    assert ok not in {item["document_id"] for item in body["items"]}
    # their jobs are active now, so a second call queues nothing
    assert api.client.post(f"{API}/jobs/reprocess-failed").json()["count"] == 0
    api.worker.run_until_idle()
    assert api.client.get(f"{API}/documents/{broken_ids[0]}").json()["status"] == "FAILED"


# --- corrections ----------------------------------------------------------------------------------


def test_patch_invoice_records_correction_and_revalidates(api: Api, tmp_path: Path) -> None:
    [doc_id] = api.process(("bad.pdf", _pdf(tmp_path, _replace("Total: 247.50", "Total: 300.00"))))
    invoice = api.client.get(f"{API}/documents/{doc_id}/results").json()["invoices"][0]
    assert invoice["needs_review"] is True

    response = api.client.patch(f"{API}/invoices/{invoice['id']}", json={"total": "247.50", "customer_name": "Globex Corp"})
    assert response.status_code == 200, response.text
    corrected = response.json()
    assert corrected["total"] == "247.50" and corrected["needs_review"] is False
    assert corrected["field_source"]["total"] == "manual" and corrected["field_confidence"]["total"] == 1.0
    assert "TOTAL_MISMATCH" not in {i["code"] for i in corrected["issues"]}
    assert {(c["field"], c["old_value"], c["new_value"]) for c in corrected["corrections"]} == {
        ("total", "300.00", "247.50"),
        ("customer_name", "Globex Corporation", "Globex Corp"),
    }
    assert api.client.get(f"{API}/documents/{doc_id}").json()["needs_review"] is False
    events = api.client.get(f"{API}/documents/{doc_id}/history").json()["events"]
    assert events[-1]["event_type"] == "invoice_corrected" and events[-1]["data"]["fields"] == ["customer_name", "total"]

    # the correction is searchable at once and survives reprocessing
    assert api.client.get(f"{API}/search", params={"q": "Globex Corp", "mode": "keyword"}).json()["total"] == 1
    api.client.post(f"{API}/documents/{doc_id}/reprocess")
    api.worker.run_until_idle()
    again = api.client.get(f"{API}/documents/{doc_id}/results").json()["invoices"][0]
    assert again["total"] == "247.50" and again["field_source"]["total"] == "manual" and len(again["corrections"]) == 2


def test_patch_line_items_replaces_them(api: Api, tmp_path: Path) -> None:
    [doc_id] = api.process(("inv.pdf", _pdf(tmp_path)))
    invoice_id = api.client.get(f"{API}/documents/{doc_id}/results").json()["invoices"][0]["id"]
    items = [{"description": "Steel bolts", "quantity": "10", "unit_price": "12.50", "amount": "125.00"}]
    corrected = api.client.patch(f"{API}/invoices/{invoice_id}", json={"line_items": items}).json()
    assert [i["description"] for i in corrected["line_items"]] == ["Steel bolts"]
    assert "SUBTOTAL_MISMATCH" in {i["code"] for i in corrected["issues"]}  # 125.00 != subtotal 225.00
    assert api.client.patch(f"{API}/invoices/{invoice_id}", json={"line_items": None}).json()["line_items"] == []


@pytest.mark.parametrize(
    "body",
    [{}, {"currency": "usd"}, {"total": "abc"}, {"invoice_date": "15/03/2024"}, {"unknown_field": "x"}, {"total": "1.234"}],
)
def test_patch_rejects_invalid_bodies(api: Api, tmp_path: Path, body: dict) -> None:
    [doc_id] = api.process(("inv.pdf", _pdf(tmp_path)))
    invoice_id = api.client.get(f"{API}/documents/{doc_id}/results").json()["invoices"][0]["id"]
    response = api.client.patch(f"{API}/invoices/{invoice_id}", json=body)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_patch_conflicts_while_document_is_processing(api: Api, tmp_path: Path) -> None:
    [doc_id] = api.process(("inv.pdf", _pdf(tmp_path)))
    invoice_id = api.client.get(f"{API}/documents/{doc_id}/results").json()["invoices"][0]["id"]
    api.client.post(f"{API}/documents/{doc_id}/reprocess")
    assert api.client.patch(f"{API}/invoices/{invoice_id}", json={"total": "1.00"}).status_code == 409


def test_get_invoice(api: Api, tmp_path: Path) -> None:
    [doc_id] = api.process(("inv.pdf", _pdf(tmp_path)))
    invoice_id = api.client.get(f"{API}/documents/{doc_id}/results").json()["invoices"][0]["id"]
    invoice = api.client.get(f"{API}/invoices/{invoice_id}").json()
    assert invoice["id"] == invoice_id and invoice["document_id"] == doc_id


# --- cross-verify ---------------------------------------------------------------------------------


def test_cross_verify_pdf_against_excel(api: Api, tmp_path: Path) -> None:
    rows = [
        ["Invoice No", "Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"],
        ["INV-2024-0042", "2024-03-15", "Acme Trading Ltd", "Globex Corporation", 225, 22.5, 250, "USD"],
        ["INV-2024-0099", "2024-03-20", "Acme Trading Ltd", "Globex Corporation", 10, 1, 11, "USD"],
    ]
    pdf_id, xlsx_id = api.process(("inv.pdf", _pdf(tmp_path)), ("export.xlsx", make_xlsx(tmp_path / "e.xlsx", {"Sheet1": rows}).read_bytes()))
    response = api.client.post(f"{API}/cross-verify", json={"document_a": pdf_id, "document_b": xlsx_id})
    assert response.status_code == 200
    result = response.json()
    assert result["consistent"] is False
    [match] = result["matched"]
    assert match["invoice_number"] == "INV-2024-0042"
    assert {"field": "total", "value_a": "247.50", "value_b": "250.00"} in match["differences"]
    assert [u["invoice_number"] for u in result["only_in_b"]] == ["INV-2024-0099"] and result["only_in_a"] == []

    missing = api.client.post(f"{API}/cross-verify", json={"document_a": pdf_id, "document_b": "nope"})
    assert missing.status_code == 404


# --- auth -----------------------------------------------------------------------------------------


def test_api_key_protects_every_endpoint_but_health(settings: Settings) -> None:
    keyed = settings.model_copy(update={"api_key": "s3cret"})
    with TestClient(create_app(keyed)) as client:
        assert client.get(f"{API}/documents").status_code == 401
        assert client.get(f"{API}/search", params={"q": "x"}).status_code == 401
        assert client.post(f"{API}/jobs/reprocess-failed").status_code == 401
        assert client.get(f"{API}/documents", headers={"X-API-Key": "s3cret"}).status_code == 200
        assert client.get(f"{API}/health").status_code == 200
