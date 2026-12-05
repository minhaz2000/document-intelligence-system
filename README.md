# AI-Powered Document Intelligence System

Upload invoices (PDF, scanned images, spreadsheets), extract structured data with an LLM plus a
rule-based fallback, validate it, and search it through a REST API and a Next.js UI.

> **Status:** Phase 5 of 8 — backend complete: ingestion (type detection, PDF text/OCR, image
> preprocessing, spreadsheets, CSV, corrupted-file handling), extraction (segmentation, Gemini + rules,
> grounding), validation (rules, duplicates, cross-verification), worker with retries, the full REST API,
> and keyword / semantic / hybrid search. Frontend, evaluation and final docs follow in later phases.
> This README is completed in the final phase.

## Quick start (Windows, backend only)

Requires Python 3.11+ and, for scanned PDFs and images, [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki)
(the installer does not add it to PATH; set its full path in `.env`, e.g.
`TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe`).

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy ..\.env.example ..\.env      # optional: edit values
uvicorn app.main:create_app --factory --reload --port 8000
```

- Health: <http://localhost:8000/api/v1/health>
- OpenAPI docs: <http://localhost:8000/docs>

By default the API uses a SQLite file at `backend/var/app.db` and stores uploads in `backend/var/uploads/`.

## Worker

Heavy work (OCR, LLM, validation) runs in a separate process that claims jobs from the `jobs` table:

```powershell
cd backend
.\.venv\Scripts\python -m app.worker          # poll every WORKER_POLL_INTERVAL seconds
.\.venv\Scripts\python -m app.worker --once   # process runnable jobs, then exit
```

The pipeline: detect type -> read pages (OCR where needed) -> split into invoices -> extract (Gemini or
rules) -> grounding check -> re-apply earlier manual corrections -> validation (arithmetic, dates,
numbers, confidence, duplicates) -> index for search (FTS + embeddings) -> store.
File problems (corrupted, encrypted, empty, wrong type) end as `FAILED` with a readable
`error_message`. Other errors are retried with exponential backoff up to `JOB_MAX_ATTEMPTS`.

The schema has no migrations yet. After pulling schema changes, delete `backend/var/app.db` so it is
recreated.

## API (all under `/api/v1`, interactive docs at `/docs`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/documents` | upload one or more files (multipart field `files`); 202 with a document id and job id per file |
| GET | `/documents` | list; filters `status`, `needs_review`, `file_type`, `supplier`, `date_from`/`date_to`, `amount_min`/`amount_max`; `page`, `page_size` |
| GET | `/documents/{id}` | metadata, status, progress, latest job |
| GET | `/documents/{id}/results` | invoices, line items, validation issues, corrections |
| GET | `/documents/{id}/text` | extracted text per page (`offset`, `limit`) |
| GET | `/documents/{id}/history` | processing events |
| POST | `/documents/{id}/reprocess` | queue a new run (manual corrections are kept and re-applied) |
| GET / PATCH | `/invoices/{id}` | read / manually correct fields (stored as old/new values, re-validated) |
| GET | `/jobs/{id}` | job status, attempts, progress |
| POST | `/jobs/reprocess-failed` | re-queue every FAILED document |
| GET | `/search?q=&mode=keyword\|semantic\|hybrid` | invoice search with the same filters as the list |
| POST | `/cross-verify` | `{document_a, document_b}`: match invoices by number, report field differences |
| GET | `/health` | liveness, DB, LLM/Tesseract availability (never requires the API key) |

When `API_KEY` is set, every endpoint except `/health` requires the header `X-API-Key`. Errors always
have the shape `{"error": {"code", "message", "details"}}`.

Semantic search uses Gemini embeddings (`EMBEDDING_MODEL`, `EMBEDDING_DIM`) when a key is set, and an
offline hashing vectorizer otherwise; both are stored, so search keeps working without the API.

## Tests

```powershell
cd backend
.\.venv\Scripts\python -m pytest -q
```

OCR tests use the real Tesseract from `TESSERACT_CMD` (or PATH) and are skipped with a clear reason
when it is not installed. Unit tests mock the LLM. Opt-in smoke tests call the real Gemini API for
extraction and embeddings (need `GEMINI_API_KEY`, `LLM_MODEL` and `EMBEDDING_MODEL` in `.env`):

```powershell
$env:RUN_LIVE_LLM = "1"; .\.venv\Scripts\python -m pytest -q -m live
```

## Repository layout (so far)

```
backend/app/
  config.py        settings from env / .env
  models.py        SQLAlchemy models (documents, pages, jobs, processing_events, invoices,
                   line_items, validation_issues, corrections, embeddings, search_texts)
  storage/         database.py (engine/session, SQLite WAL), files.py (upload storage, SHA-256)
  queue/           base.py (shared job lifecycle), db_queue.py (local), rq_queue.py (Redis/RQ)
  ingestion/       detect.py (magic bytes), pdf.py (page streaming + OCR fallback), ocr.py (Tesseract),
                   image_preprocess.py, images.py (JPEG/PNG/TIFF frames), spreadsheet.py (XLSX/XLS/CSV)
  extraction/      segmenter.py (multi-invoice split), rule_extractor.py, llm_extractor.py (Gemini),
                   prompts.py, grounding.py (anti-hallucination), normalize.py, service.py (orchestration)
  validation/      rules.py, duplicates.py, crossverify.py, corrections.py, service.py
  search/          embeddings.py (Gemini + hashing), vector_store.py (numpy / pgvector),
                   keyword.py (FTS5 / tsvector), indexer.py, service.py (hybrid RRF)
  api/             documents.py, jobs.py, corrections.py (invoices), search.py, crossverify.py, health.py
  pipeline.py      document processing run by the worker
  worker.py        job loop with retries, heartbeat, stale-job recovery
  errors.py        uniform error JSON
  deps.py          settings, session, queue, storage, search + optional X-API-Key auth
backend/tests/     pytest suite
docs/design_decisions.md
```

Design choices are recorded in [docs/design_decisions.md](docs/design_decisions.md).
