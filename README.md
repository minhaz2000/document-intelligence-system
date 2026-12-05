# AI-Powered Document Intelligence System

Upload invoices as PDFs, scanned images or spreadsheets; the system reads them (with OCR where
needed), extracts structured invoice data with Google Gemini or a rule-based fallback, removes values
the model cannot back up with the source text, validates the numbers, flags what needs a human, and
makes everything searchable through a REST API and a Next.js UI.

Take-home assessment for the AI Automation Engineer role at Care Guide, by Md. Minhazur Rahman Mim.
Developed with Claude Code (AI-assisted) under the candidate's direction and review; see
[AI_DISCLOSURE.md](AI_DISCLOSURE.md).

**Contents:** [Features](#features-mapped-to-the-tasks) · [Architecture](#architecture) ·
[Quick start](#quick-start-windows) · [Using it](#using-it) · [API](#api-summary) ·
[Tests](#tests) · [Evaluation](#evaluation-results) · [Production mode](#production-mode-docker-compose) ·
[What was not tested](#what-was-not-tested) · [Limitations](#limitations) · [Future work](#future-work) ·
[Repository layout](#repository-layout)

## Features mapped to the tasks

| Task | What is implemented | Main code |
|---|---|---|
| **1. Document processing** | Several files per upload: PDF, JPG/JPEG, PNG, TIFF (multi-frame), XLSX, XLS, CSV. Type from magic bytes; a mismatching extension or unsupported type is rejected. Size limit (`MAX_FILE_SIZE_MB`, default 50), sanitised names, UUID storage paths, SHA-256. PDFs streamed page by page: pdfplumber text, or (under `OCR_TEXT_THRESHOLD` characters) render with pypdfium2 at 300 DPI, preprocess, Tesseract OCR; method, OCR confidence and character count stored per page; progress per page. Image preprocessing: grayscale, upscale, autocontrast, median denoise, Otsu binarisation, orientation fix with Tesseract OSD and small-angle deskew; the better of original and preprocessed OCR is kept. Spreadsheets: every sheet, header-row detection, column synonym table, one-row-per-invoice and one-row-per-line-item layouts; CSV delimiter and encoding sniffing. Corrupted, encrypted and empty files end as `FAILED` with a specific message. Multi-invoice files are split into segments with page ranges. | `backend/app/ingestion/`, `extraction/segmenter.py` |
| **2. AI extraction** | Output schema per invoice with `field_confidence`, `field_source` and `extraction_method`. Gemini (`google-genai`) at temperature 0 with a JSON schema; the prompt forbids guessing or computing values. Grounding check: every value must appear in the source text (whitespace, case, thousand separators and date formats normalised), otherwise it is nulled with `UNGROUNDED_VALUE`. Rule extractor (regex + keyword proximity) when there is no key or the LLM fails after 3 attempts with exponential backoff. Spreadsheet rows skip the LLM. Long segments chunked and merged. ISO dates, `Decimal` money, ISO 4217 currency or null. | `backend/app/extraction/` |
| **3. Validation** | Issues `{code, severity, field, message, expected, actual}`: `MISSING_FIELD`, `INVALID_NUMBER`, `INVALID_DATE`, `LINE_ITEM_MISMATCH`, `SUBTOTAL_MISMATCH`, `TOTAL_MISMATCH` (tolerance 0.01, configurable), `DUPLICATE_FILE`, `DUPLICATE_INVOICE`, `UNGROUNDED_VALUE`, `LOW_CONFIDENCE`; `needs_review` on any error or a low-confidence required field. Cross-verification of two documents (PDF↔PDF, PDF↔Excel): invoices matched by number, field-level differences. | `backend/app/validation/` |
| **4. REST API** | All endpoints under `/api/v1` with OpenAPI docs at `/docs` (see [API summary](#api-summary)). Optional `X-API-Key`. One error JSON shape. Heavy work only in the worker: atomic job claim, heartbeat, retries with backoff, stale-job recovery, event log. Manual corrections stored as old/new values, re-validated, and re-applied after reprocessing. | `backend/app/api/`, `worker.py`, `queue/` |
| **5. Database and search** | Tables `documents`, `pages`, `jobs`, `processing_events`, `invoices`, `line_items`, `validation_issues`, `corrections`, `embeddings`, `search_texts` with the required indexes ([docs/schema.md](docs/schema.md)). Keyword search: SQLite FTS5 (BM25) + structured filters; semantic: cosine over embeddings (Gemini, or an offline hashing vectorizer); hybrid: reciprocal rank fusion. PostgreSQL `tsvector` + pgvector implementations behind the same interfaces. | `backend/app/models.py`, `search/` |
| **6. Frontend** | Next.js App Router + TypeScript + CSS modules, no UI kit. Upload (drag and drop, per-file state), Documents (status badges, progress bars polled every 2 s, filters), Document detail (fields with confidence, line items, highlighted issues, inline correction, text tab, history tab, reprocess), Search (mode toggle, filters). | `frontend/` |
| **7. Tests and evaluation** | pytest suite over every module and endpoint (LLM mocked; Tesseract tests skip when it is missing). Synthetic dataset generator with ground truth (digital and scanned PDFs, JPG/PNG/TIFF at four noise levels, multi-invoice PDF, XLSX/XLS/CSV, planted errors, duplicates, corrupted files). Evaluation script that runs the real API and worker and writes the report. | `backend/tests/`, `scripts/` |

## Architecture

```mermaid
```mermaid
flowchart LR
    UI["Next.js UI"] -->|"upload"| API["FastAPI REST API"]
    API --> FS[("File storage")]
    API --> DB[("Database: SQLite or PostgreSQL")]
    API -->|"job"| Q["Job queue: DB table or Redis RQ"]
    Q --> W1["Worker: detect file type"]
    W1 --> W2["Read text or OCR"]
    W2 --> W3["Split into invoices"]
    W3 --> W4["Extract with Gemini or rules"]
    W4 --> W5["Grounding check"]
    W5 --> W6["Validate and find duplicates"]
    W6 --> W7["Index for search"]
    W7 --> DB
    UI -->|"results, search, corrections"| API
```
```

Local mode (default, used for all testing): SQLite + FTS5, numpy vector search, a database job table
and `python -m app.worker`. Production mode: PostgreSQL + pgvector and Redis + RQ, selected by
`DATABASE_URL` and `QUEUE_BACKEND`, sharing all business logic. Details:
[docs/architecture.md](docs/architecture.md); database: [docs/schema.md](docs/schema.md); every
judgement call: [docs/design_decisions.md](docs/design_decisions.md).

## Quick start (Windows)

Requires Python 3.11+, Node.js 20+ (tested with Node 26 / npm 11) and, for scanned PDFs and images,
[Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki) (the installer does not add it to PATH;
set its full path in `.env`, e.g. `TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe`).
Docker is not needed.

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

Without `GEMINI_API_KEY` everything still works offline: the rule extractor replaces the LLM and a
hashing vectorizer replaces Gemini embeddings. The model names live only in `.env` (`LLM_MODEL`,
`EMBEDDING_MODEL`; see `.env.example`).

Then run the three processes, each in its own PowerShell window, from the repository root:

```powershell
# 1. API  -> http://localhost:8000/docs
cd backend; .\.venv\Scripts\python -m uvicorn app.main:create_app --factory --port 8000

# 2. Worker (OCR, extraction, validation, embeddings)
cd backend; .\.venv\Scripts\python -m app.worker

# 3. Frontend -> http://localhost:3000
cd frontend; npm run dev
```

- UI: <http://localhost:3000>
- OpenAPI docs: <http://localhost:8000/docs>
- Health: <http://localhost:8000/api/v1/health>

Try it with the files in [`data/samples/`](data/samples/) (a digital PDF, a 6-invoice PDF, an XLSX, a CSV,
a clean scanned JPG, a noisy scanned PNG and a corrupted PDF). [docs/walkthrough_script.md](docs/walkthrough_script.md) is a step-by-step demo.

By default the API uses a SQLite file at `backend/var/app.db` and stores uploads in
`backend/var/uploads/`. There are no migrations: after pulling schema changes (or for a clean demo),
stop the API and worker and delete `backend\var\app.db*`; it is recreated on start.

For a production build of the frontend use `npm run build` and then `npm start` instead of `npm run dev`.

## Using it

| Page | What it does |
|---|---|
| Upload (`/`) | drag-and-drop or pick several files; each file has its own upload state (uploading, uploaded, failed, rejected with the API's message), then a live processing progress bar |
| Documents (`/documents`) | table with status badges, progress bars (polled every 2 s while anything is queued or processing), filters (status, needs review, file type, supplier), pagination, "Reprocess failed" |
| Document detail (`/documents/{id}`) | fields with confidence and source, field and line-item issues highlighted, inline edit and "Save correction" (PATCH, re-validated; correction history shown), extracted text per page (method, OCR confidence), processing history, Reprocess button |
| Search (`/search`) | query box, keyword / semantic / hybrid toggle, filters (supplier, date and amount range, review, file type), matched terms highlighted, links to the document |

The frontend's only runtime dependencies are `next`, `react` and `react-dom`. It reads the API base URL
from `NEXT_PUBLIC_API_URL` (default `http://localhost:8000/api/v1`) and sends `NEXT_PUBLIC_API_KEY` as
`X-API-Key` when set (visible in the browser, so only for local demos). The API's `CORS_ORIGINS` must
include the UI's origin.

The worker (`python -m app.worker`, or `--once` to process what is queued and exit) runs: detect type →
read pages (OCR where needed) → split into invoices → extract (Gemini or rules) → grounding check →
re-apply earlier manual corrections → validation → index for search (FTS + embeddings) → store. File
problems end as `FAILED` with a readable `error_message`; other errors are retried with exponential
backoff up to `JOB_MAX_ATTEMPTS`; a job whose worker died is re-queued after `JOB_STALE_SECONDS`.

## API summary

All under `/api/v1`; interactive docs at `/docs`.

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

## Tests

```powershell
cd backend
.\.venv\Scripts\python -m pytest -q
```

The output of the last full run is saved in [reports/test_results.txt](reports/test_results.txt). Its
summary line (copied from that file): `306 passed, 2 skipped in 43.36s`.

The suite covers file-type detection; corrupted, empty and encrypted files; digital PDF text; the
scanned-PDF OCR path; image preprocessing; multi-frame TIFF; multi-sheet XLSX, XLS, CSV encodings and
delimiters; the rule extractor; the LLM extractor with a mocked client (including a hallucinated value
removed by grounding); every validation rule; duplicates; segmentation; every API endpoint; worker
retry and failure; cross-verification; search; and a check that [AI_DISCLOSURE.md](AI_DISCLOSURE.md)
still contains the exact runtime prompt. OCR tests use the real Tesseract (`TESSERACT_CMD` or PATH) and
are skipped with a reason when it is not installed. Two opt-in smoke tests call the real Gemini API
(they are the two skips in the saved run):

```powershell
$env:RUN_LIVE_LLM = "1"; .\.venv\Scripts\python -m pytest -q -m live
```

## Evaluation results

A synthetic dataset (`scripts/generate_dataset.py --n 60 --seed 42`: 52 files, 63 invoices with known
ground truth, including planted errors, duplicates and 6 broken files) was run through the real API and
worker by `scripts/evaluate.py --mode both`, once offline with the rule extractor and once with Gemini.
The table below is written by that script; no number in it was typed by hand.

```powershell
cd backend
.\.venv\Scripts\python ..\scripts\generate_dataset.py --n 60 --seed 42   # data/files + data/ground_truth.json
.\.venv\Scripts\python ..\scripts\evaluate.py --mode rules               # offline; or llm / both (needs GEMINI_API_KEY)
```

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

How to read it (all from [reports/evaluation.md](reports/evaluation.md)):

- **By file type**, digital PDFs, the multi-invoice PDF and all spreadsheet formats are near perfect in
  both modes; the errors are concentrated in OCR'd inputs (scanned PDFs, JPG, PNG, TIFF). By noise
  level, the "high" noise images are almost unreadable for Tesseract in both modes, so the LLM cannot
  recover them either.
- **Validation precision is low because extraction misses, not because the rules misfire.** The report
  traces every unexpected issue to a missed or misread value, and all of them come from OCR'd inputs
  (most are `MISSING_FIELD` on high-noise scans). Recall of planted errors is higher than precision, and
  every invoice with a planted error was flagged for review in llm mode.
- **Failure rate** counts the 6 deliberately broken files among 52; all of them failed (or were
  rejected) with a specific message, and every valid document completed.
- **Timing** is single-process on an 8 GB laptop and, in llm mode, includes network latency and
  rate-limit backoff on a free-tier key; it is not a throughput benchmark.

The full report also has per-field accuracy, accuracy by file type and noise level, per-code issue
detection, a per-file status table, every field error, and a generated limitations section. Raw numbers
are in `reports/evaluation.json`.

## Production mode (docker-compose)

> **Not tested.** `docker-compose.yml`, `backend/Dockerfile` and `frontend/Dockerfile` were written
> on a machine without Docker (and without the disk space to install it) and have never been built or
> run. Treat them as a starting point to verify, not as a working deployment.

```powershell
docker compose up --build                     # postgres (pgvector), redis, api, worker, web
docker compose up --build --scale worker=3    # several RQ workers
```

Services: `postgres` (`pgvector/pgvector:pg16`), `redis`, `api` (FastAPI on :8000), `worker` (RQ worker
with scheduler, same image as the API, `QUEUE_BACKEND=rq`), `web` (Next.js on :3000). API and workers
share an uploads volume. Gemini settings are read from `.env` if present. Extra Python dependencies for
this mode are in `backend/requirements-prod.txt`.

## What was not tested

Stated plainly so nobody has to guess:

- **PostgreSQL + pgvector**: `PostgresKeywordIndex` (`tsvector`, GIN, `ts_rank`) and `PgVectorStore`
  (`CREATE EXTENSION vector`, `<=>`) are written but have never run against a real PostgreSQL; only the
  tsquery builder is unit-tested. All tests and the evaluation use SQLite.
- **Redis + RQ**: `RQQueue` and the RQ worker entry point have never run against a real Redis. The job
  lifecycle they share with the local queue (claim, heartbeat, retry, stale recovery) is tested
  through `DBQueue`.
- **docker-compose and both Dockerfiles**: never built or run (see above).
- **Very long PDFs**: the pipeline streams pages and commits per page, but the longest PDF processed in
  tests and evaluation has 6 pages; nothing near 1000 pages was run.
- **Frontend**: no automated UI tests. `npm run build` type-checks it, and it was checked by hand end to
  end on this machine (upload, progress, correction, reprocess, search).
- **Real invoices**: accuracy was measured only on synthetic invoices (see Limitations).
- **Live Gemini** is covered by two opt-in smoke tests and the llm evaluation run, not by the default
  test run.

## Limitations

- **Noisy scans.** Accuracy drops sharply on low-quality images; on the "high" noise level almost
  nothing is read in either mode (see the noise-level table in the report). The LLM only sees what OCR
  produced, so it cannot fix text Tesseract could not read.
- **OCR character confusions** in invoice numbers (`TI` read as `T1`, `71`) are kept as read: the
  grounding check guarantees values come from the text, not that the text is right. A reviewer can fix
  them inline.
- **Supplier detection** without labels relies on heuristics; on two invoices that print no supplier
  name, a "Currency:" line was taken as the supplier in both modes (listed among the field errors in
  the report).
- **Synthetic data.** Three layout templates and one font family; real invoices (logos, stamps,
  handwriting, phone photos) will score lower. The report notes that two generic rule-extractor bugs
  found by the first rules run were fixed before the final run, so the run is not fully blind.
- **Rate limits.** On a free-tier Gemini key, extraction is slow (requests per minute quota); after
  three failed attempts the rule extractor takes over, so documents still complete.
- **Semantic search** offline uses a hashing vectorizer (word overlap, not meaning); real semantic
  matching needs the Gemini embedding model. Corrections update the keyword index but not the
  embeddings.
- **Single-node local mode.** SQLite with one writer is fine for a demo and a few workers, not for
  heavy concurrent load; production mode is untested.

## Future work

- **Scaling to 1000-page PDFs across multiple workers:** split a document into page-range jobs
  (render + OCR in parallel on many workers, each committing its pages), then one final job that
  segments, extracts, validates and indexes once all pages are stored. The streaming pipeline and the
  per-page `pages` rows already fit this shape.
- **Page-level parallelism inside a worker:** OCR pages in a small process pool (bounded by RAM),
  since Tesseract is CPU-bound and the slowest step.
- Run and harden production mode (PostgreSQL, pgvector, Redis/RQ, docker-compose) with integration
  tests in CI; add Alembic migrations.
- Better OCR for poor scans (adaptive thresholding per region, a stronger OCR engine or a vision-capable
  LLM on the page image), and invoice-number repair from known supplier patterns.
- Re-embed invoices after manual corrections; a cross-verify page in the UI; frontend tests.
- Evaluate on a small set of real, anonymised invoices.

## Repository layout

```
backend/app/
  main.py          FastAPI app factory, routers, CORS, error handlers
  config.py        settings from env / .env
  models.py        SQLAlchemy models (see docs/schema.md)
  schemas.py       Pydantic request/response models and the InvoiceExtraction schema
  storage/         database.py (engine/session, SQLite WAL), files.py (upload storage, SHA-256)
  queue/           base.py (shared job lifecycle), db_queue.py (local), rq_queue.py (Redis/RQ)
  ingestion/       detect.py (magic bytes), pdf.py (page streaming + OCR fallback), ocr.py (Tesseract),
                   image_preprocess.py, images.py (JPEG/PNG/TIFF frames), spreadsheet.py (XLSX/XLS/CSV)
  extraction/      segmenter.py, rule_extractor.py, llm_extractor.py (Gemini), prompts.py,
                   grounding.py (anti-hallucination), normalize.py, service.py (orchestration)
  validation/      rules.py, duplicates.py, crossverify.py, corrections.py, service.py
  search/          embeddings.py (Gemini + hashing), vector_store.py (numpy / pgvector),
                   keyword.py (FTS5 / tsvector), indexer.py, service.py (hybrid RRF)
  api/             documents.py, jobs.py, corrections.py (invoices), search.py, crossverify.py, health.py
  pipeline.py      document processing run by the worker
  worker.py        job loop with retries, heartbeat, stale-job recovery; RQ entry point
  errors.py        uniform error JSON
  deps.py          settings, session, queue, storage, search + optional X-API-Key auth
backend/tests/     pytest suite
backend/Dockerfile API + worker image (production mode, untested)
frontend/          Next.js app: app/ (pages), components/, lib/ (typed API client); Dockerfile (untested)
scripts/           generate_dataset.py (synthetic invoices + ground truth), evaluate.py (metrics report)
data/              ground_truth.json and samples/ (the generated dataset itself is git-ignored)
reports/           evaluation.md, evaluation.json, test_results.txt (generated)
docs/              architecture.md, schema.md, design_decisions.md, walkthrough_script.md
docker-compose.yml production mode (untested)
AI_DISCLOSURE.md   how AI was used to build this, master spec, runtime prompt
.env.example       every setting, with defaults; copy to .env (git-ignored)
```
