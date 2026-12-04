# AI-Powered Document Intelligence System

Upload invoices (PDF, scanned images, spreadsheets), extract structured data with an LLM plus a
rule-based fallback, validate it, and search it through a REST API and a Next.js UI.

> **Status:** Phase 2 of 8 — scaffold, configuration, models, storage/queue interfaces, health endpoint,
> and document ingestion (type detection, PDF text/OCR, image preprocessing, spreadsheets, CSV,
> corrupted-file handling). Extraction, validation, the full API, frontend, evaluation and docs
> follow in later phases. This README is completed in the final phase.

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

## Tests

```powershell
cd backend
.\.venv\Scripts\python -m pytest -q
```

OCR tests use the real Tesseract from `TESSERACT_CMD` (or PATH) and are skipped with a clear reason
when it is not installed.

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
  api/health.py    GET /api/v1/health
  errors.py        uniform error JSON
  deps.py          settings + optional X-API-Key auth
backend/tests/     pytest suite
docs/design_decisions.md
```

Design choices are recorded in [docs/design_decisions.md](docs/design_decisions.md).
