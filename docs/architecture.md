# Architecture

## Processing flow

```mermaid
flowchart LR
    UI["Next.js UI<br/>Upload / Documents / Detail / Search"] -->|"POST /documents<br/>(multipart)"| API
    API["FastAPI<br/>/api/v1"] -->|"magic-byte check, size limit,<br/>SHA-256, UUID path"| FS[("File storage<br/>backend/var/uploads")]
    API -->|"document + job rows"| DB[("Database<br/>SQLite / PostgreSQL")]
    API -->|enqueue job id| Q{{"Queue<br/>DB job table / Redis + RQ"}}
    Q --> W

    subgraph W["Worker process (python -m app.worker)"]
        direction TB
        D["detect type"] --> I["ingest<br/>PDF text per page / OCR / sheets"]
        I --> S["segment<br/>split multi-invoice files"]
        S --> X["extract<br/>Gemini, rules fallback,<br/>spreadsheet column mapping"]
        X --> G["ground<br/>drop values not in source text"]
        G --> C["re-apply manual corrections"]
        C --> V["validate<br/>arithmetic, dates, numbers,<br/>confidence, duplicates"]
        V --> E["index<br/>FTS text + embeddings"]
    end

    W -->|"pages, invoices, line items,<br/>issues, events, progress"| DB
    FS --> W
    DB --> API
    API -->|"JSON (polled every 2 s)"| UI
```

1. **Upload (request thread).** `POST /api/v1/documents` accepts several files. Each file is checked
   (size, magic bytes must agree with the extension, not empty), stored under a generated UUID path with
   its SHA-256, and gets a `documents` row and a `jobs` row. The response (202) returns ids at once.
   Nothing slow (OCR, LLM, embeddings) runs in the request.
2. **Queue.** Local mode: the `jobs` table itself is the queue; workers claim a job atomically with a
   conditional `UPDATE`. Production mode: the API also pushes the job id to Redis and RQ workers run
   `app.worker.run_job(job_id)`. Job state (attempts, heartbeat, backoff) stays in the database in both
   modes, so the business logic is identical.
3. **Worker pipeline** ([`backend/app/pipeline.py`](../backend/app/pipeline.py)):
   - *detect*: type from magic bytes (PDF, JPEG, PNG, TIFF, XLSX, XLS, CSV).
   - *ingest*: PDFs page by page (pdfplumber text; pages under `OCR_TEXT_THRESHOLD` characters are
     rendered with pypdfium2 at `OCR_DPI` and OCR'd with Tesseract after preprocessing); images frame by
     frame (multi-frame TIFF); spreadsheets sheet by sheet with header detection and a column synonym
     table. Each page is committed as it is read and the job progress is updated, so a long PDF never
     holds all page images in memory.
   - *segment*: a page that starts with invoice header keywords and a new invoice number starts a new
     invoice; each segment keeps its page range (spreadsheets: sheet and rows).
   - *extract*: Gemini with temperature 0 and a JSON schema (prompt in
     [`extraction/prompts.py`](../backend/app/extraction/prompts.py)); long segments are chunked and merged.
     Without a key, or after 3 failed attempts with exponential backoff, the regex/keyword rule extractor
     is used. Spreadsheet rows skip the LLM.
   - *ground*: every LLM value must appear in the source text (after normalising whitespace, case,
     thousand separators and date formats); otherwise it is set to null with an `UNGROUNDED_VALUE` issue.
   - *corrections*: manual corrections from earlier runs are re-applied to the same segment.
   - *validate*: required fields, numbers, dates, line item / subtotal / total arithmetic (tolerance
     0.01), duplicate file and duplicate invoice, low confidence; sets `needs_review`.
   - *index*: search text for FTS5 / tsvector and an embedding per invoice (Gemini, or an offline
     hashing vectorizer).
4. **Failures.** File problems (corrupted, encrypted, empty, wrong type) raise a typed ingestion error:
   the job fails at once and the document becomes `FAILED` with a readable `error_message`. Any other
   exception is logged as an event and retried with exponential backoff up to `JOB_MAX_ATTEMPTS`. Jobs
   whose heartbeat stops (worker killed) are re-queued after `JOB_STALE_SECONDS`.
5. **Read side.** The API serves documents, results, page text, history, search and cross-verification
   from the database. The UI polls every 2 s while something is queued or processing.

## Components

```mermaid
flowchart TB
    subgraph backend/app
        api["api/<br/>documents, jobs, corrections,<br/>search, crossverify, health"]
        ingestion["ingestion/<br/>detect, pdf, ocr,<br/>image_preprocess, images, spreadsheet"]
        extraction["extraction/<br/>segmenter, rule_extractor, llm_extractor,<br/>prompts, grounding, normalize"]
        validation["validation/<br/>rules, duplicates, crossverify, corrections"]
        search["search/<br/>keyword, embeddings, vector_store, service"]
        queue["queue/<br/>base, db_queue, rq_queue"]
        storage["storage/<br/>database, files"]
        pipeline["pipeline.py + worker.py"]
    end
    api --> queue
    api --> storage
    api --> search
    api --> validation
    pipeline --> ingestion
    pipeline --> extraction
    pipeline --> validation
    pipeline --> search
    pipeline --> queue
    pipeline --> storage
```

The database, queue and vector store sit behind small interfaces, chosen at start-up from the
environment:

| Concern | Interface | Local (default, tested) | Production mode (written, **not run**) |
|---|---|---|---|
| Database | SQLAlchemy engine (`DATABASE_URL`) | SQLite file, WAL mode | PostgreSQL 16 |
| Queue | `JobQueue` (`QUEUE_BACKEND`) | `DBQueue`: job table + `python -m app.worker` | `RQQueue`: Redis + RQ worker |
| Keyword search | `KeywordIndex` | FTS5 virtual table, BM25 | `tsvector` GIN index, `ts_rank` |
| Vector search | `VectorStore` | float32 blobs, cosine in numpy | pgvector `<=>` |

See [schema.md](schema.md) for the tables and [design_decisions.md](design_decisions.md) for the reasons
behind each choice.

## Scaling notes

The worker is stateless apart from the database and file storage, so more worker processes can claim
jobs in parallel today (the claim is atomic). For very long PDFs (about 1000 pages) the next step would
be page-level jobs: one job renders and OCRs a page range, and a final job segments, extracts and
validates once all pages are stored. That is not implemented; see "Future work" in the README.
