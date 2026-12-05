# AI-Powered Document Intelligence System

Upload invoices (PDF, scanned images, spreadsheets), extract structured data with an LLM plus a
rule-based fallback, validate it, and search it through a REST API and a Next.js UI.

> **Status:** Phases 1-7 of 8 done: ingestion, extraction (Gemini + rules + grounding), validation,
> worker, full REST API and search, Next.js frontend, synthetic dataset generator and evaluation
> (results below, measured by `scripts/evaluate.py`). Final docs and docker-compose follow in Phase 8;
> this README is completed then.

## Quick start (Windows)

Requires Python 3.11+, Node.js 20+ (tested with Node 26 / npm 11) and, for scanned PDFs and images,
[Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) (the installer does not add it to PATH;
set its full path in `.env`, e.g. `TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe`).

One-time setup, in PowerShell from the repository root:

```powershell
copy .env.example .env                       # then edit: TESSERACT_CMD, optional GEMINI_API_KEY
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
cd ..\frontend
npm install
copy .env.example .env.local                 # optional: only if the API is not on localhost:8000
cd ..
```

Then run the three processes, each in its own PowerShell window, from the repository root:

```powershell
# 1. API  -> http://localhost:8000/docs
cd backend; .\.venv\Scripts\python -m uvicorn app.main:create_app --factory --port 8000

# 2. Worker (OCR, extraction, validation, embeddings)
cd backend; .\.venv\Scripts\python -m app.worker

# 3. Frontend -> http://localhost:3000
cd frontend; npm run dev
```

For a production build of the frontend use `npm run build` and then `npm start` instead of `npm run dev`.

- Health: <http://localhost:8000/api/v1/health>
- OpenAPI docs: <http://localhost:8000/docs>
- UI: <http://localhost:3000>

## Frontend

Next.js (App Router, TypeScript, plain CSS modules); the only runtime dependencies are `next`, `react`
and `react-dom`. It reads the API base URL from `NEXT_PUBLIC_API_URL` (default
`http://localhost:8000/api/v1`) and sends `NEXT_PUBLIC_API_KEY` as `X-API-Key` when set (visible in the
browser, so only for local demos). The API's `CORS_ORIGINS` must include the UI's origin.

| Page | What it does |
|---|---|
| Upload (`/`) | drag-and-drop or pick several files; each file has its own upload state (uploading, uploaded, failed, rejected with the API's message), then a live processing progress bar |
| Documents (`/documents`) | table with status badges, progress bars (polled every 2 s while anything is queued or processing), filters (status, needs review, file type, supplier), pagination, "Reprocess failed" |
| Document detail (`/documents/{id}`) | fields with confidence and source, field and line-item issues highlighted, inline edit and "Save correction" (PATCH, re-validated; correction history shown), extracted text per page (method, OCR confidence), processing history, Reprocess button |
| Search (`/search`) | query box, keyword / semantic / hybrid toggle, filters (supplier, date and amount range, review, file type), matched terms highlighted, links to the document |

Verified once end to end on this machine (API, worker and `npm run dev` running; 2026-12-05): uploaded
`data/samples/multi_invoice.pdf` and `data/samples/invoices_eu.csv` in the UI, watched both reach
COMPLETED, corrected a planted total mismatch inline (the issue cleared and the document left review),
reprocessed the document (the correction was re-applied), and ran a hybrid search. There are no
automated frontend tests; `npm run build` type-checks the code.

By default the API uses a SQLite file at `backend/var/app.db` and stores uploads in `backend/var/uploads/`.

## Worker

Heavy work (OCR, LLM, validation) runs in a separate process that claims jobs from the `jobs` table
(already started in the quick start above):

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

## Evaluation results

Synthetic dataset (`scripts/generate_dataset.py --n 60 --seed 42`) run through the real pipeline by
`scripts/evaluate.py --mode both`. The table below is written by that script.

```powershell
cd backend
.\.venv\Scripts\python ..\scripts\generate_dataset.py --n 60 --seed 42   # data/files + data/ground_truth.json
.\.venv\Scripts\python ..\scripts\evaluate.py --mode rules               # offline; or llm / both (needs GEMINI_API_KEY)
```

The full report (per-field accuracy, accuracy by file type and noise level, line items, issue detection,
timing, per-file statuses and generated limitations) is in
[reports/evaluation.md](reports/evaluation.md), with raw numbers in `reports/evaluation.json`.

<!-- EVALUATION:START -->
_Copied by `scripts/evaluate.py` on 2026-12-05 12:39:15 (UTC); full report: [reports/evaluation.md](reports/evaluation.md)._

| Metric | rules | llm |
|---|---|---|
| Overall field accuracy | 85.9% (504 fields) | 88.7% (504 fields) |
| Line items precision / recall / F1 | 97.3% / 71.4% / 82.4% | 88.9% / 78.8% / 83.5% |
| Validation issues precision / recall | 34.0% / 72.7% | 40.9% / 81.8% |
| Invoices found | 63 / 63 (+0 spurious) | 63 / 63 (+0 spurious) |
| Document success rate | 100.0% | 100.0% |
| Document failure rate (all files) | 11.5% | 11.5% |
| Bad files failed with a message | 100.0% | 100.0% |
| Time per document mean / p50 / p95 | 5.81 s / 4.83 s / 16.43 s | 13.28 s / 9.41 s / 43.34 s |
| Time per page mean / p50 / p95 | 5.66 s / 4.83 s / 16.43 s | 12.01 s / 9.12 s / 38.52 s |
<!-- EVALUATION:END -->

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
scripts/           generate_dataset.py (synthetic invoices + ground truth), evaluate.py (metrics report)
reports/           evaluation.md / evaluation.json / test_results.txt (generated)
frontend/
  app/             page.tsx (Upload), documents/page.tsx (list), documents/[id]/ (detail, InvoiceCard),
                   search/page.tsx, layout.tsx, globals.css
  components/      Nav, StatusBadge, ProgressBar
  lib/             api.ts (typed client, error envelope), types.ts (mirrors schemas.py), format.ts,
                   usePolling.ts
docs/design_decisions.md
```

Design choices are recorded in [docs/design_decisions.md](docs/design_decisions.md).
