"""Search: embedders (hashing, Gemini mocked), FTS5 index sync, query sanitising, RRF, and the
/search endpoint in keyword, semantic and hybrid mode with filters."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.ingestion import IngestionOptions
from app.main import API_PREFIX, create_app
from app.models import Document, Embedding, Invoice, ProcessingEvent, SearchText
from app.pipeline import DocumentProcessor
from app.queue import DBQueue
from app.search import SearchIndexer, build_embedders
from app.search.embeddings import EmbeddingError, GeminiEmbedder, HashingEmbedder, cosine_top_k
from app.search.indexer import upsert_search_text
from app.search.keyword import PostgresKeywordIndex, SqliteKeywordIndex, query_terms
from app.search.service import InvoiceFilters, reciprocal_rank_fusion
from app.search.vector_store import NumpyVectorStore
from app.storage.files import LocalFileStorage
from app.worker import Worker
from tests.factories import INVOICE_LINES, make_text_pdf, make_xlsx

API = API_PREFIX

# --- embedders ------------------------------------------------------------------------------------


def test_hashing_embedder_is_deterministic_unit_length_and_lexical() -> None:
    embedder = HashingEmbedder(dim=512)
    vectors = embedder.embed(["steel bolts and copper wire", "Steel Bolts", "office chairs and desks", ""], "document")
    assert vectors.shape == (4, 512) and vectors.dtype == np.float32
    assert np.allclose(np.linalg.norm(vectors[:3], axis=1), 1.0) and not vectors[3].any()
    assert np.array_equal(vectors, embedder.embed(["steel bolts and copper wire", "Steel Bolts", "office chairs and desks", ""], "query"))
    query = embedder.embed(["bolt"], "query")[0]  # sub-word overlap via character trigrams
    assert vectors[0] @ query > vectors[2] @ query
    assert embedder.model == "hashing-v1-512"


class _FakeModels:
    def __init__(self, dim: int, failures: int = 0, error: Exception | None = None) -> None:
        self.dim, self.failures, self.error, self.calls = dim, failures, error, []

    def embed_content(self, model: str, contents: list[str], config: object) -> SimpleNamespace:
        self.calls.append((model, list(contents), config))
        if len(self.calls) <= self.failures:
            raise self.error or ConnectionError("temporary")
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[float(len(t))] + [1.0] * (self.dim - 1)) for t in contents])


def _gemini(models: _FakeModels, dim: int = 8, retries: int = 3) -> GeminiEmbedder:
    return GeminiEmbedder("embed-model", dim, client=SimpleNamespace(models=models), max_retries=retries, retry_base_seconds=0, sleep=lambda _: None)


def test_gemini_embedder_batches_normalises_and_sets_task() -> None:
    models = _FakeModels(dim=8)
    vectors = _gemini(models).embed([f"text {i}" for i in range(150)], "document")
    assert vectors.shape == (150, 8) and np.allclose(np.linalg.norm(vectors, axis=1), 1.0)
    assert [len(call[1]) for call in models.calls] == [100, 50]
    config = models.calls[0][2]
    assert config.task_type == "RETRIEVAL_DOCUMENT" and config.output_dimensionality == 8
    _gemini(models).embed(["q"], "query")
    assert models.calls[-1][2].task_type == "RETRIEVAL_QUERY"
    assert _gemini(models).model == "embed-model@8"


def test_gemini_embedder_retries_transient_errors() -> None:
    models = _FakeModels(dim=8, failures=2)
    assert _gemini(models).embed(["x"], "document").shape == (1, 8)
    assert len(models.calls) == 3


def test_gemini_embedder_gives_up_on_permanent_errors() -> None:
    error = RuntimeError("forbidden")
    error.code = 403  # type: ignore[attr-defined]
    models = _FakeModels(dim=8, failures=99, error=error)
    with pytest.raises(EmbeddingError, match="forbidden"):
        _gemini(models).embed(["x"], "document")
    assert len(models.calls) == 1


def test_gemini_embedder_rejects_wrong_dimension() -> None:
    models = _FakeModels(dim=4)
    with pytest.raises(EmbeddingError, match="size 8"):
        _gemini(models, dim=8, retries=1).embed(["x"], "document")


def test_build_embedders_prefers_gemini_and_always_has_hashing(settings: Settings) -> None:
    assert [e.model for e in build_embedders(settings)] == ["hashing-v1-2048"]
    keyed = settings.model_copy(update={"gemini_api_key": "k", "embedding_model": "gemini-embedding-001", "embedding_dim": 768})
    assert [e.model for e in build_embedders(keyed)] == ["gemini-embedding-001@768", "hashing-v1-2048"]


def test_cosine_top_k_orders_best_first() -> None:
    matrix = np.array([[1, 0], [0, 1], [0.6, 0.8]], dtype=np.float32)
    assert [i for i, _ in cosine_top_k(np.array([1, 0], dtype=np.float32), matrix, 2)] == [0, 2]
    assert cosine_top_k(np.array([1, 0], dtype=np.float32), np.zeros((0, 2), dtype=np.float32), 3) == []


# --- keyword query building -----------------------------------------------------------------------


def test_query_terms_strip_syntax() -> None:
    assert query_terms('INV-2024-0042 "acme" OR* (x') == [["inv", "2024", "0042"], ["acme"], ["or"], ["x"]]
    assert query_terms("  ---  ") == []


def test_sqlite_match_expression_is_safe() -> None:
    assert SqliteKeywordIndex.match_expression('INV-2024-0042 acme"') == '"inv 2024 0042" OR "acme"'
    assert SqliteKeywordIndex.match_expression("***") is None


def test_postgres_tsquery_expression() -> None:
    assert PostgresKeywordIndex.tsquery("INV-2024-0042 acme") == "(inv <-> 2024 <-> 0042) | (acme)"


def test_reciprocal_rank_fusion() -> None:
    fused = reciprocal_rank_fusion(["a", "b", "c"], ["c", "a"])
    assert [item for item, _ in fused] == ["a", "c", "b"]
    assert fused[0][1] == pytest.approx(1 / 61 + 1 / 62)


# --- index maintenance ----------------------------------------------------------------------------


def _invoice(session: Session, number: str, supplier: str) -> Invoice:
    document = Document(original_filename=f"{number}.pdf", stored_path="x", size_bytes=1, sha256="0" * 64)
    invoice = Invoice(invoice_number=number, supplier_name=supplier, segment_index=0)
    document.invoices.append(invoice)
    session.add(document)
    session.flush()
    return invoice


def _fts_ids(session: Session, query: str) -> list[str]:
    return [hit.invoice_id for hit in SqliteKeywordIndex().search(session, query, 10)]


def test_fts_index_follows_inserts_updates_and_cascading_deletes(session_factory: sessionmaker[Session]) -> None:
    indexer = SearchIndexer([HashingEmbedder(64)], NumpyVectorStore())
    with session_factory() as session:
        invoice = _invoice(session, "INV-7", "Acme Trading")
        indexer.index_invoice(session, invoice, "Thank you for ordering titanium screws")
        session.commit()
        assert _fts_ids(session, "titanium") == [invoice.id]
        assert _fts_ids(session, "inv-7") == [invoice.id]

        invoice.supplier_name = "Zenith Metals"
        upsert_search_text(session, invoice)
        session.commit()
        assert _fts_ids(session, "zenith") == [invoice.id] and _fts_ids(session, "acme") == []
        assert _fts_ids(session, "titanium") == [invoice.id]  # body kept

        session.execute(delete(Invoice).where(Invoice.id == invoice.id))  # FK cascade, as in reprocessing
        session.commit()
        assert session.scalar(select(SearchText.id)) is None
        assert _fts_ids(session, "titanium") == []
        assert session.execute(text("SELECT count(*) FROM search_fts")).scalar() == 0


def test_indexer_failure_of_one_embedder_keeps_the_others(session_factory: sessionmaker[Session]) -> None:
    broken = _gemini(_FakeModels(dim=8, failures=99), retries=1)
    indexer = SearchIndexer([broken, HashingEmbedder(64)], NumpyVectorStore())
    with session_factory() as session:
        invoice = _invoice(session, "INV-8", "Acme")
        warnings = indexer.index_invoice(session, invoice, "body")
        assert len(warnings) == 1 and warnings[0].startswith("embed-model@8")
        assert list(session.scalars(select(Embedding.model))) == ["hashing-v1-64"]


def test_invoice_filters_build_no_query_when_empty() -> None:
    assert InvoiceFilters().candidate_invoices() is None


# --- /search end to end ---------------------------------------------------------------------------


def _lines(number: str, supplier: str, item: str, total: str) -> list[str]:
    return [
        "INVOICE",
        f"Invoice No: {number}",
        "Invoice Date: 2024-03-15",
        f"Supplier: {supplier}",
        "Customer: Globex Corporation",
        f"{item} 1 {total} {total}",
        f"Subtotal: {total}",
        "Tax: 0.00",
        f"Total: {total} USD",
    ]


@pytest.fixture
def search_app(settings: Settings, tmp_path: Path) -> Iterator[TestClient]:
    """App with three processed documents: two PDFs and a spreadsheet."""
    app: FastAPI = create_app(settings)
    with TestClient(app) as client:
        state = app.state
        processor = DocumentProcessor(settings, state.session_factory, storage=state.file_storage, ingestion_options=IngestionOptions(ocr=None))
        files = [
            ("a.pdf", make_text_pdf(tmp_path / "a.pdf", [_lines("INV-100", "Acme Trading Ltd", "Steel bolts M8", "125.00")], with_table=False).read_bytes()),
            ("b.pdf", make_text_pdf(tmp_path / "b.pdf", [_lines("INV-200", "Nimbus Office Supply", "Ergonomic office chairs", "900.00")], with_table=False).read_bytes()),
            ("c.xlsx", make_xlsx(tmp_path / "c.xlsx", {"S": [["Invoice No", "Supplier", "Total", "Currency"], ["X-300", "Delta Logistics", 40, "EUR"]]}).read_bytes()),
        ]
        response = client.post(f"{API}/documents", files=[("files", f) for f in files])
        assert response.status_code == 202
        Worker(state.queue, processor, state.session_factory).run_until_idle()
        yield client


def _search(client: TestClient, **params: object) -> dict:
    response = client.get(f"{API}/search", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_keyword_search_ranks_and_highlights(search_app: TestClient) -> None:
    body = _search(search_app, q="bolts", mode="keyword")
    assert body["semantic_model"] is None and body["total"] == 1
    [hit] = body["items"]
    assert hit["invoice_number"] == "INV-100" and hit["filename"] == "a.pdf" and hit["keyword_rank"] == 1
    assert "«bolts»" in hit["snippet"].lower()
    assert _search(search_app, q="INV-200", mode="keyword")["items"][0]["invoice_number"] == "INV-200"
    assert _search(search_app, q="delta", mode="keyword")["items"][0]["invoice_number"] == "X-300"  # spreadsheet fields
    assert _search(search_app, q='"; DROP TABLE invoices; --', mode="keyword")["total"] == 0


def test_semantic_search_uses_hashing_model_offline(search_app: TestClient) -> None:
    body = _search(search_app, q="office chair", mode="semantic")
    assert body["semantic_model"] == "hashing-v1-2048"
    assert body["items"][0]["invoice_number"] == "INV-200" and body["items"][0]["semantic_rank"] == 1
    assert body["items"][0]["snippet"] is None


def test_hybrid_search_fuses_both_lists(search_app: TestClient) -> None:
    body = _search(search_app, q="steel bolts", mode="hybrid")
    top = body["items"][0]
    assert top["invoice_number"] == "INV-100" and top["keyword_rank"] == 1 and top["semantic_rank"] == 1
    assert top["score"] == pytest.approx(2 / 61, abs=1e-6)


def test_search_filters(search_app: TestClient) -> None:
    def numbers(**params: object) -> set[str]:
        return {hit["invoice_number"] for hit in _search(search_app, q="invoice delta", mode="hybrid", **params)["items"]}

    assert numbers() == {"INV-100", "INV-200", "X-300"}
    assert numbers(file_type="xlsx") == {"X-300"}
    assert numbers(supplier="nimbus") == {"INV-200"}
    assert numbers(amount_min="100", amount_max="200") == {"INV-100"}
    assert numbers(date_from="2024-01-01") == {"INV-100", "INV-200"}
    assert numbers(status="FAILED") == set()


def test_search_validates_parameters(search_app: TestClient) -> None:
    assert search_app.get(f"{API}/search", params={"q": ""}).status_code == 422
    assert search_app.get(f"{API}/search", params={"q": "x", "mode": "fuzzy"}).status_code == 422


def test_semantic_search_falls_back_to_hashing_when_gemini_query_fails(search_app: TestClient) -> None:
    app = search_app.app
    service = app.state.search  # type: ignore[attr-defined]
    broken = _gemini(_FakeModels(dim=8, failures=99), retries=1)
    with app.state.session_factory() as session:  # type: ignore[attr-defined]
        invoice = session.scalars(select(Invoice)).first()
        NumpyVectorStore().add(session, document_id=invoice.document_id, invoice_id=invoice.id, segment_index=0, model=broken.model, vector=np.ones(8), content_hash="h")
        session.commit()
    service.embedders = [broken, *service.embedders]
    assert _search(search_app, q="office chair", mode="semantic")["semantic_model"] == "hashing-v1-2048"


def test_worker_logs_embedding_failure_and_document_still_completes(settings: Settings, session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    storage = LocalFileStorage(settings.upload_dir)
    queue = DBQueue(session_factory, retry_base_seconds=0)
    indexer = SearchIndexer([_gemini(_FakeModels(dim=8, failures=99), retries=1), HashingEmbedder(64)], NumpyVectorStore())
    processor = DocumentProcessor(settings, session_factory, storage=storage, ingestion_options=IngestionOptions(ocr=None), indexer=indexer)
    with make_text_pdf(tmp_path / "a.pdf", [INVOICE_LINES]).open("rb") as handle:
        stored = storage.save(handle, "a.pdf", 10_000_000)
    with session_factory() as session:
        document = Document(original_filename="a.pdf", stored_path=stored.key, size_bytes=stored.size_bytes, sha256=stored.sha256)
        session.add(document)
        session.flush()
        queue.enqueue(session, document.id)
        session.commit()
        doc_id = document.id
    Worker(queue, processor, session_factory).run_until_idle()
    with session_factory() as session:
        assert session.get(Document, doc_id).status.value == "COMPLETED"  # type: ignore[union-attr]
        events = list(session.scalars(select(ProcessingEvent.event_type).where(ProcessingEvent.document_id == doc_id)))
        assert "embedding_failed" in events
        assert list(session.scalars(select(Embedding.model))) == ["hashing-v1-64"]
