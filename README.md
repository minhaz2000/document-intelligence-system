# AI-Powered Document Intelligence System

Upload invoices (PDF, scanned images, spreadsheets), extract structured data with an LLM plus a
rule-based fallback, validate it, and search it through a REST API and a Next.js UI.

> **Status:** Phase 3 of 8 — scaffold, configuration, models, storage/queue interfaces, health endpoint,
> document ingestion (type detection, PDF text/OCR, image preprocessing, spreadsheets, CSV,
> corrupted-file handling), and extraction (invoice segmentation, rule-based and Gemini extractors,
> grounding check). Validation, the full API, frontend, evaluation and docs follow in later phases. This README is completed in the final phase.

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
rules) -> grounding check -> validation (arithmetic, dates, numbers, confidence, duplicates) -> store.
File problems (corrupted, encrypted, empty, wrong type) end as `FAILED` with a readable
`error_message`. Other errors are retried with exponential backoff up to `JOB_MAX_ATTEMPTS`.

The schema has no migrations yet. After pulling schema changes, delete `backend/var/app.db` so it is
recreated.

## Tests

```powershell
cd backend
.\.venv\Scripts\python -m pytest -q
```

OCR tests use the real Tesseract from `TESSERACT_CMD` (or PATH) and are skipped with a clear reason
when it is not installed. Unit tests mock the LLM. One opt-in smoke test calls the real Gemini API
(needs `GEMINI_API_KEY` and `LLM_MODEL` in `.env`):

```powershell
$env:RUN_LIVE_LLM = "1"; .\.venv\Scripts\python -m pytest -q -m live
```

## Repository layout (so far)

```
backend/app/
  config.py        settings from env / .env
  models.py        SQLAlchemy models (documents, pages, jobs, processing_events, invoices,
                   line_items, validation_issues, corrections, embeddings)
  storage/         database.py (engine/session, SQLite WAL), files.py (upload storage, SHA-256)
  queue/           base.py (shared job lifecycle), db_queue.py (local), rq_queue.py (Redis/RQ)
  ingestion/       detect.py (magic bytes), pdf.py (page streaming + OCR fallback), ocr.py (Tesseract),
                   image_preprocess.py, images.py (JPEG/PNG/TIFF frames), spreadsheet.py (XLSX/XLS/CSV)
  extraction/      segmenter.py (multi-invoice split), rule_extractor.py, llm_extractor.py (Gemini),
                   prompts.py, grounding.py (anti-hallucination), normalize.py, service.py (orchestration)
  api/health.py    GET /api/v1/health
  errors.py        uniform error JSON
  deps.py          settings + optional X-API-Key auth
backend/tests/     pytest suite
docs/design_decisions.md
```

Design choices are recorded in [docs/design_decisions.md](docs/design_decisions.md).
