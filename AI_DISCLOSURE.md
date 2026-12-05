# AI disclosure

## How this project was built

The code, tests, scripts and documentation in this repository were developed with **Claude Code**
(Anthropic's AI coding assistant, AI-assisted development) under the direction and review of
**Md. Minhazur Rahman Mim**.

- The work followed the master specification below (`CLAUDE.md`), provided by the candidate. It fixes
  the stack, the repository layout, the requirements of Tasks 1–7, the non-negotiable rules (never
  invent values, graceful failure, no secrets in git, machine limits) and the order of work in eight
  phases.
- Claude Code implemented one phase per instruction from the candidate, who reviewed each result.
  After each phase the tests were run, failures were fixed, and the phase was committed
  (see `git log`).
- Design choices made where the specification was open are recorded in
  [docs/design_decisions.md](docs/design_decisions.md).
- Every number in `reports/` and in the README results table is produced by `scripts/evaluate.py`
  and `pytest`; none is typed by hand.

## Runtime use of AI

At runtime the system calls Google Gemini (model from the `LLM_MODEL` environment variable) to
extract invoice fields from document text, and a Gemini embedding model (`EMBEDDING_MODEL`) for
semantic search. Both are optional: without `GEMINI_API_KEY` the system uses a rule-based extractor
and an offline hashing vectorizer. LLM output is never trusted as is:

- temperature 0 and a JSON schema constrain the response;
- the prompt tells the model to use null for missing values and never to guess or compute them;
- a grounding check removes any value that does not appear in the source text and records an
  `UNGROUNDED_VALUE` issue;
- validation rules (arithmetic, dates, duplicates, confidence) flag the invoice for human review.

### Runtime extraction prompt

Copied from [`backend/app/extraction/prompts.py`](backend/app/extraction/prompts.py) (prompt version
1). A unit test (`backend/tests/test_disclosure.py`) fails if this copy and the code
drift apart.

System instruction:

```text
You extract structured data from the text of ONE business invoice.
The text may come from OCR and may contain recognition errors, page headers/footers or table fragments.

Rules:
1. Copy values from the text. Use null when a value is not present in the text.
2. Never guess, infer or compute missing values. Do not calculate a subtotal, tax or total from other
   numbers, do not fill in a currency that is not written, and do not invent line items.
3. invoice_date: the issue date of the invoice (not the due date), formatted YYYY-MM-DD. If the written
   date is ambiguous (e.g. 03/04/2026), read it as day/month/year.
4. Amounts, quantities and prices: plain decimal strings without currency symbols or thousand separators,
   using "." as the decimal separator (e.g. "1,234.50" -> "1234.50", "1.234,50" -> "1234.50").
5. currency: an ISO 4217 code (e.g. BDT, USD, EUR) only if a code, symbol or currency word is written in the text; otherwise null.
6. supplier_name is the party issuing the invoice; customer_name is the party being billed.
7. line_items: one entry per billed line in the order they appear; omit subtotal/tax/total rows.
8. confidence: for each top-level field, a number from 0 to 1 for how clearly the text states the value
   (1 = explicitly labelled and legible, lower when OCR noise or layout makes it uncertain, 0 when null).
9. Return only JSON matching the schema.
```

User message (`{text}` is the segment text, or one chunk of it when the segment is long):

```text
Invoice text (part {part} of {parts}):
<<<
{text}
>>>
```

Response JSON schema (passed to the API as the structured-output schema):

```json
{
  "type": "object",
  "properties": {
    "invoice_number": {
      "type": [
        "string",
        "null"
      ]
    },
    "invoice_date": {
      "type": [
        "string",
        "null"
      ]
    },
    "supplier_name": {
      "type": [
        "string",
        "null"
      ]
    },
    "customer_name": {
      "type": [
        "string",
        "null"
      ]
    },
    "subtotal": {
      "type": [
        "string",
        "null"
      ]
    },
    "tax": {
      "type": [
        "string",
        "null"
      ]
    },
    "total": {
      "type": [
        "string",
        "null"
      ]
    },
    "currency": {
      "type": [
        "string",
        "null"
      ]
    },
    "line_items": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "description": {
            "type": [
              "string",
              "null"
            ]
          },
          "quantity": {
            "type": [
              "string",
              "null"
            ]
          },
          "unit_price": {
            "type": [
              "string",
              "null"
            ]
          },
          "amount": {
            "type": [
              "string",
              "null"
            ]
          }
        },
        "required": [
          "description",
          "quantity",
          "unit_price",
          "amount"
        ]
      }
    },
    "confidence": {
      "type": "object",
      "properties": {
        "invoice_number": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "invoice_date": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "supplier_name": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "customer_name": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "subtotal": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "tax": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "total": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        },
        "currency": {
          "type": "number",
          "minimum": 0,
          "maximum": 1
        }
      }
    }
  },
  "required": [
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
    "line_items",
    "confidence"
  ]
}
```

## Master specification (`CLAUDE.md`)

Reproduced from [`CLAUDE.md`](CLAUDE.md). Only formatting artefacts of the original paste were cleaned
(Markdown backslash escapes such as `\_` removed, `&#x20;` shown as a space, repeated blank lines
collapsed); the wording is unchanged.

```text
CLAUDE.md — Master Spec: AI-Powered Document Intelligence System

You are building a take-home assessment for an AI Automation Engineer role at Care Guide. Candidate: Md. Minhazur Rahman Mim. Hard deadline: submit by 5 Dec 2026, evening (Asia/Dhaka). Work through the PHASES at the bottom one at a time. After each phase: run the tests, fix failures, update README if needed, and git commit. Do not start the next phase until told to.

0. Non-negotiable rules

Never invent values. Not in extraction output, not in the evaluation report, not in docs. Every metric in reports/ must be produced by running scripts/evaluate.py. Never type a number by hand.

Machine constraints: Windows 11, 8 GB RAM, under 2 GB free disk. So:

No Docker required for local dev. No PyTorch, no local LLMs, no sentence-transformers.

Keep Python deps small (see stack). Keep the frontend dependency-light (no UI kits).

Must run with plain python + npm on Windows. Use pathlib, no POSIX-only commands in scripts.

Graceful failure everywhere: a corrupted/unsupported file must end as status FAILED with a readable error_message — it must never crash the API or the worker.

Secrets: API keys only via .env (git-ignored). Provide .env.example. Never commit keys.

Code quality: type hints, small modules, docstrings on public functions, no dead code.

When a requirement is ambiguous, choose the simplest robust option and record the decision in docs/design_decisions.md (one short paragraph each: decision, alternatives, why).

1. Stack

Layer	Local (default)	Production mode (docker-compose)

API	Python 3.11+, FastAPI, Uvicorn, Pydantic v2	same

DB	SQLite via SQLAlchemy 2.x + FTS5 for keyword search	PostgreSQL 16 + pgvector

Queue	DB-backed job table + separate worker process (python -m app.worker)	Redis + RQ (same job interface)

Vectors	embeddings stored as float32 blobs, cosine search in numpy	pgvector

OCR	Tesseract via pytesseract (path from TESSERACT_CMD env)	Tesseract in container

PDF	pdfplumber (text + tables), pypdfium2 to render pages for OCR (no Poppler needed)	same

Images	Pillow (+ numpy) preprocessing	same

Sheets	pandas + openpyxl (xlsx), xlrd (xls), csv with encoding/delimiter sniffing	same

LLM	Google Gemini via google-genai SDK, model from LLM_MODEL env	same

Embeddings	Gemini embedding model from EMBEDDING_MODEL env; fallback: hashing-vectorizer (sklearn-free, pure numpy) when no key	same

Frontend	Next.js (App Router, TypeScript), plain CSS modules	same

Tests	pytest, httpx TestClient; LLM mocked in unit tests	same

Abstract the DB, queue and vector store behind small interfaces (app/storage/, app/queue/, app/search/) so the local and production modes share all business logic. Select via DATABASE_URL and QUEUE_BACKEND env vars. Check current Gemini model names in the SDK docs; do not hardcode a model name anywhere except .env.example.

2. Repository layout

backend/

  app/

    main.py            # FastAPI app, routers, CORS, error handlers

    config.py          # pydantic-settings

    models.py          # SQLAlchemy models

    schemas.py         # Pydantic request/response + InvoiceExtraction schema

    api/               # documents.py, search.py, jobs.py, corrections.py, crossverify.py

    ingestion/         # detect.py, pdf.py, ocr.py, image_preprocess.py, spreadsheet.py

    extraction/        # llm_extractor.py, rule_extractor.py, grounding.py, segmenter.py, prompts.py

    validation/        # rules.py, duplicates.py, crossverify.py

    search/            # embeddings.py, vector_store.py, keyword.py

    queue/             # base.py, db_queue.py, rq_queue.py

    worker.py

  tests/

  requirements.txt

frontend/              # Next.js app

scripts/

  generate_dataset.py

  evaluate.py

data/                  # generated dataset (git-ignored except ground_truth.json + a few samples)

reports/               # evaluation.md, test_results.txt (generated)

docs/                  # architecture.md, schema.md, design_decisions.md, walkthrough_script.md

docker-compose.yml

AI_DISCLOSURE.md

README.md

.env.example

3. Task 1 — Document processing

Accept multiple files per request: PDF, JPG/JPEG, PNG, TIFF (multi-frame), XLSX, XLS, CSV.

Detect type by magic bytes, not just extension; reject mismatches and unsupported types.

Upload limits: configurable max size per file (default 50 MB); sanitize filenames; store files under a generated UUID path; compute SHA-256 for exact-duplicate detection.

PDFs: process page by page (streaming, never load all page images at once — PDFs can be ~1000 pages). For each page: extract text with pdfplumber; if text is too short (configurable threshold, e.g. < 30 chars) treat as scanned → render with pypdfium2 at 300 DPI → preprocess → OCR. Record per page: method (text|ocr), OCR mean confidence, char count. Update job progress per page.

Image preprocessing for poor quality: grayscale, upscale small images, autocontrast, denoise (median filter), Otsu-style binarization, orientation/deskew using Tesseract OSD when available. Keep the original and the preprocessed result's OCR confidence; use whichever is higher.

Spreadsheets: every sheet; detect header row; map columns to invoice fields via a synonym table (e.g. "Inv No", "Invoice #", "Bill No" → invoice_number). Support both layouts: (a) one row per invoice, (b) one row per line item grouped by invoice number.

CSV: sniff delimiter, try utf-8 / utf-8-sig / cp1252 / latin-1.

Corrupted / encrypted / empty files → FAILED with specific error_message.

Invoice segmentation for multi-invoice files: a long PDF may contain many invoices. Split into segments when a page starts a new invoice (header keywords + a new invoice-number pattern). Each segment becomes one invoice record linked to its page range.

4. Task 2 — AI extraction

Output schema (per invoice):

json

{

  "invoice_number": null, "invoice_date": null, "supplier_name": null, "customer_name": null,

  "subtotal": null, "tax": null, "total": null, "currency": null,

  "line_items": [{"description": null, "quantity": null, "unit_price": null, "amount": null}],

  "field_confidence": {"invoice_number": 0.0},

  "field_source": {"invoice_number": "llm|rules|spreadsheet|manual"},

  "extraction_method": "llm|rules|spreadsheet"

}

Dates normalized to ISO YYYY-MM-DD; amounts as decimals (use Decimal, never float for money); currency as ISO 4217 code when determinable, else null.

LLM call: temperature 0, JSON-schema constrained output, the prompt says explicitly: use null when a value is not present; never guess or compute missing values. Keep the prompt in extraction/prompts.py and copy it into AI_DISCLOSURE.md.

Grounding check (anti-hallucination): after the LLM returns, verify every scalar value appears in the source text (normalized: whitespace, case, thousand separators, date formats). Ungrounded values are set to null, confidence 0, and an UNGROUNDED_VALUE validation issue is recorded.

Rule-based extractor (regex + keyword proximity) runs when no API key is set, when the LLM call fails after retries (exponential backoff, max 3), or as a cross-check. Spreadsheet rows skip the LLM.

Long documents: send only the segment's text, chunked if over a token budget; merge results.

5. Task 3 — Validation

Each issue: {code, severity: error|warning, field, message, expected, actual}. Rules (tolerance 0.01, configurable):

MISSING_FIELD for each required field (invoice_number, invoice_date, supplier_name, total).

INVALID_NUMBER (non-numeric, negative where not allowed, absurd magnitude).

INVALID_DATE (unparseable, or in the future).

LINE_ITEM_MISMATCH: quantity × unit_price ≠ amount.

SUBTOTAL_MISMATCH: Σ line amounts ≠ subtotal.

TOTAL_MISMATCH: subtotal + tax ≠ total.

DUPLICATE_FILE (same SHA-256) and DUPLICATE_INVOICE (same normalized supplier + invoice_number).

UNGROUNDED_VALUE, LOW_CONFIDENCE (OCR or field confidence under threshold). needs_review = true if any error-severity issue or any low-confidence required field. Cross-verification (from the scenario): endpoint comparing two documents (PDF↔PDF, PDF↔Excel): match invoices by invoice_number, report field-level differences.

6. Task 4 — REST API (all under /api/v1, OpenAPI docs at /docs)

POST /documents (multipart, multiple files) → document ids + job ids (202)

GET /documents (filters: status, needs_review, file_type, supplier, date range, amount range; pagination)

GET /documents/{id} metadata + status + progress

GET /documents/{id}/results invoices, line items, validation issues

GET /documents/{id}/text extracted text per page

GET /documents/{id}/history processing events

PATCH /invoices/{id} manual correction → stores old/new values in corrections, re-runs validation

POST /documents/{id}/reprocess and POST /jobs/reprocess-failed

GET /jobs/{id} status/progress

GET /search?q=&mode=keyword|semantic|hybrid&...filters

POST /cross-verify {document_a, document_b}

GET /health Optional API-key auth via X-API-Key when API_KEY env is set. Consistent error JSON. Heavy work (OCR, LLM, embeddings) only in the worker, never in the request thread. Worker: claims jobs atomically, heartbeat, retries with max attempts, marks stale jobs, logs events.

7. Task 5 — Database

Tables: documents, pages (text, method, ocr_confidence), jobs, processing_events, invoices, line_items, validation_issues, corrections, embeddings (invoice/segment id, vector blob, model). Indexes on status, sha256, (supplier_norm, invoice_number), invoice_date, total. SQLite: FTS5 virtual table over page text + key invoice fields. Postgres: tsvector + pgvector. Write docs/schema.md with a Mermaid ER diagram matching the actual models. Search: keyword (FTS + structured filters), semantic (cosine over embeddings), hybrid (reciprocal rank fusion).

8. Task 6 — Frontend (Next.js)

Pages: Upload (drag-and-drop, multiple files, per-file upload state) · Documents (table with status badges, progress bars via polling every 2 s, needs-review filter) · Document detail (fields with confidence, line items, validation issues highlighted, inline edit + save correction, extracted text tab, history tab, reprocess button) · Search (query box, mode toggle, filters). API base URL from NEXT_PUBLIC_API_URL. Clean, simple, accessible; no heavy libraries.

9. Task 7 — Tests and evaluation

Tests (pytest, run with pytest -q, save output to reports/test_results.txt): file-type detection, corrupted/empty/encrypted files, digital PDF text, scanned PDF → OCR path, image preprocessing, TIFF multi-frame, xlsx multi-sheet, xls, csv encodings/delimiters, rule extractor, LLM extractor with mocked client (incl. hallucinated value removed by grounding), every validation rule, duplicates, segmentation, every API endpoint, worker retry/failure, cross-verify. Tests needing Tesseract are skipped with a clear reason if it is not installed.

Dataset — scripts/generate_dataset.py --n 60 --seed 42: synthetic invoices with known ground truth, varied layouts/suppliers/currencies (BDT, USD, EUR), written as: digital PDFs (reportlab), scanned PDFs and JPG/PNG/TIFF (rendered + rotation, blur, noise, low contrast at several levels), multi-invoice PDF, XLSX (multi-sheet, both layouts), CSV, plus deliberately planted errors (wrong totals, missing fields, duplicates) and corrupted files. Writes data/ground_truth.json including which validation issues each invoice should trigger.

Evaluation — scripts/evaluate.py --mode rules|llm|both: runs the real pipeline and writes reports/evaluation.md + reports/evaluation.json with: per-field accuracy (exact after normalization; amounts within 0.01), overall field accuracy, line-item precision/recall/F1, accuracy by file type and by noise level, validation-issue detection precision/recall, processing time (mean, p50, p95 per document and per page), document success rate and failure rate, plus run timestamp, mode, model name and machine info. Include an honest "Limitations" section generated from the worst-performing categories.

10. Docs and deliverables

README.md: overview, features mapped to Tasks 1–7, architecture image/Mermaid, quick start for Windows (install Python, Node, Tesseract; set .env; run API, worker, frontend — exact commands), production mode via docker-compose, API summary, how to run tests and evaluation, results table (copied by evaluate.py, not by hand), limitations, future work (scaling to 1000-page PDFs across multiple workers, page-level parallelism).

docs/architecture.md: Mermaid flow (upload → storage → queue → worker: detect → ingest/OCR → segment → extract → ground → validate → embed → DB → API → UI).

docs/design_decisions.md, docs/walkthrough_script.md (a 5–7 minute screen-recording script).

AI_DISCLOSURE.md: states that the code was developed with Claude Code (AI-assisted) under the candidate's direction and review; lists this master spec and the runtime extraction prompt.

docker-compose.yml: postgres(pgvector), redis, api, worker, web. If it was not actually run, say so in the README rather than claiming it was tested.

PHASES (do one per instruction)

Scaffold repo, config, models, storage/queue interfaces, health endpoint, .env.example, tests pass.

Ingestion: type detection, PDF text/OCR, image preprocessing, spreadsheets, CSV, corruption handling + tests.

Extraction: segmenter, rule extractor, Gemini extractor, grounding check, prompts + tests (LLM mocked).

Validation, duplicates, cross-verify, worker with retries/progress + tests.

Full API (all endpoints), search (keyword/semantic/hybrid) + API tests.

Frontend (all four pages) wired to the API.

Dataset generator + evaluation script; run evaluate.py --mode rules; save test results.

Docs, docker-compose, README, AI_DISCLOSURE; final full test run; clean commit.
```
