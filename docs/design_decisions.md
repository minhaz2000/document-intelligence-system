# Design decisions

Each entry: the decision, the alternatives considered, and why.

## Job table is the source of truth for both queue backends
**Decision:** Job state (status, attempts, heartbeat, backoff, errors) always lives in the `jobs` table. `DBQueue` workers poll that table; `RQQueue` only pushes job ids into Redis and RQ workers then claim the same row. Claim, heartbeat, complete, fail/retry and stale recovery are shared code in `app/queue/base.py`.
**Alternatives:** keep state in RQ's own job registry in production mode.
**Why:** one lifecycle implementation, identical API responses in both modes, and job history survives a Redis flush.

## Atomic claim via conditional UPDATE
**Decision:** a worker claims a job with `UPDATE jobs SET status='RUNNING' ... WHERE id=? AND status='QUEUED'` and checks the row count.
**Alternatives:** `SELECT ... FOR UPDATE SKIP LOCKED` (PostgreSQL only), file locks.
**Why:** works unchanged on SQLite and PostgreSQL; only one worker can win the row. SQLite runs in WAL mode with a busy timeout so the API and worker processes can share the file.

## Retry with exponential backoff, stale-heartbeat recovery
**Decision:** a failed attempt is re-queued with `available_at = now + base * 2^(attempt-1)` until `JOB_MAX_ATTEMPTS`; non-retryable errors (e.g. corrupted file) fail immediately. A RUNNING job whose heartbeat is older than `JOB_STALE_SECONDS` counts as a failed attempt.
**Alternatives:** fixed delay; no automatic recovery.
**Why:** transient failures (LLM rate limits) recover on their own while a crashed worker never leaves a job stuck in RUNNING.

## Naive UTC timestamps
**Decision:** all timestamps are stored as naive datetimes in UTC (`models.utcnow`).
**Alternatives:** timezone-aware columns.
**Why:** SQLite drops tz info on read, which makes aware/naive comparisons fail; naive UTC behaves the same on both backends.

## Money as `Numeric` / `Decimal`
**Decision:** amounts are `Numeric(18,2)`, quantities and unit prices `Numeric(18,4)`, always handled as `Decimal` in Python.
**Alternatives:** integer minor units; text columns.
**Why:** exact on PostgreSQL and still sortable/filterable (amount range filters, `total` index) on SQLite. SQLite stores NUMERIC with REAL affinity, so values beyond ~15 significant digits could lose precision; invoice amounts are far below that.

## String UUID keys for exposed resources
**Decision:** documents, jobs and invoices use UUID strings; internal child rows (pages, line items, issues, events, corrections, embeddings) use integer keys.
**Alternatives:** integers everywhere.
**Why:** UUIDs in URLs are not guessable/enumerable; integers are cheaper where rows are never addressed directly.

## Upload storage layout
**Decision:** files are stored as `<UPLOAD_DIR>/<2-char prefix>/<uuid>/<sanitized name>` while streaming to disk in 1 MB chunks, computing SHA-256 and enforcing the size limit on the way. Filenames are reduced to ASCII `[A-Za-z0-9._-]`, Windows reserved names are prefixed, and the extension is kept.
**Alternatives:** keep original names; hash-named files only.
**Why:** no collisions or path traversal, large uploads never sit fully in memory, and the original (sanitized) name stays readable on disk.

## App factory and public health endpoint
**Decision:** the API is built by `create_app(settings)` (run with `uvicorn app.main:create_app --factory`). `/api/v1/health` is public; every other router is mounted behind the optional `X-API-Key` check.
**Alternatives:** module-level app instance; authenticate health too.
**Why:** tests build isolated apps without import-time side effects; load balancers and docker healthchecks need an unauthenticated probe. The health response reports only booleans, never secrets.

## Pinned `opentelemetry-api<1.46`
**Decision:** `requirements.txt` pins `opentelemetry-api>=1.44,<1.46`.
**Alternatives:** pin an older FastAPI.
**Why:** current FastAPI's built-in telemetry calls `opentelemetry._logs.get_logger` with the pre-1.46 signature; with 1.46 every request raised `TypeError`. The pin was found by running the test suite.

## File type from magic bytes, extension must agree
**Decision:** the content decides the type (`%PDF-`, JPEG/PNG/TIFF signatures, ZIP containing `xl/workbook.xml` → XLSX, OLE2 with a `Workbook` stream → XLS). A present extension must match the content, otherwise the file is rejected as `FILE_TYPE_MISMATCH`; a missing extension is allowed for binary formats. CSV has no signature, so text content is accepted only with a `.csv` name. An OLE2 file holding an `EncryptionInfo` stream is reported as a password-protected Office file.
**Alternatives:** trust the extension or the client's `Content-Type`; use `python-magic`/libmagic.
**Why:** extensions and MIME headers are client-controlled; libmagic needs a native DLL on Windows. The handful of signatures we support are simple to check directly.

## Ingestion errors are permanent and typed
**Decision:** file problems raise subclasses of `IngestionError` (`UNSUPPORTED_FILE_TYPE`, `FILE_TYPE_MISMATCH`, `CORRUPTED_FILE`, `ENCRYPTED_FILE`, `EMPTY_DOCUMENT`, `OCR_UNAVAILABLE`) with a readable message. The worker will mark the document FAILED with that message and not retry.
**Alternatives:** generic exceptions; retry everything.
**Why:** retrying a corrupted file cannot succeed, and a specific message tells the user what to fix.

## PDF pages streamed, OCR only for pages without a text layer
**Decision:** `PdfReader.pages()` is a generator. Each page's text comes from pdfplumber; if it has fewer than `OCR_TEXT_THRESHOLD` characters, the page alone is rendered with pypdfium2 at `OCR_DPI` and OCR'd. The page image and pdfplumber's page cache are released before the next page. If OCR is not available, the short text is kept and a warning is recorded on the page instead of failing the whole document; image files, which have no text layer at all, fail with `OCR_UNAVAILABLE`.
**Alternatives:** OCR every page; render the whole PDF up front; require Poppler (`pdf2image`).
**Why:** constant memory for ~1000-page files, OCR cost only where needed, and pypdfium2 ships its own binary so no extra install on Windows.

## OCR original vs. preprocessed, keep the more confident result
**Decision:** every image is OCR'd twice: the grayscale original and a preprocessed copy (OSD orientation fix → upscale if narrower than 1600 px → autocontrast → 3×3 median → Otsu binarisation → projection-profile deskew of up to ±6°). The variant with the higher mean word confidence wins; both confidences are kept. Binarisation runs *before* deskew because the white fill added by rotation otherwise dominates Otsu's histogram on noisy scans (found by a failing test). Text is rebuilt from a single `image_to_data` call per variant.
**Alternatives:** preprocess only; OpenCV.
**Why:** preprocessing helps small, rotated and noisy scans but can hurt clean ones; trying both is cheap insurance. Pillow + numpy cover all the steps without OpenCV's large wheel. Tesseract OSD only detects 90° rotations, so small skew is estimated separately.

## Spreadsheets: header detection + synonym table, two layouts
**Decision:** each sheet is one page. The header is the row (among the first 20) that maps the most distinct columns (at least 2) to invoice fields via a synonym table (`Inv No`, `Invoice #`, `Bill No` → `invoice_number`; bracketed units such as `(BDT)` are ignored). If description/quantity/unit-price columns exist, rows are line items grouped by invoice number (a blank invoice number continues the invoice above; non-contiguous rows of the same number are merged); otherwise each row is one invoice. Footer rows labelled TOTAL/Subtotal are skipped. Values stay raw strings at this stage (floats rendered without float noise, dates as ISO) and are normalised in extraction.
**Alternatives:** fixed column names; asking the LLM to map columns.
**Why:** deterministic, fast, testable, and spreadsheet rows skip the LLM per the spec.

## CSV encoding and delimiter sniffing
**Decision:** a BOM selects UTF-8-sig or UTF-16; otherwise try utf-8, cp1252, latin-1 in that order. The delimiter is the one among `, ; TAB |` that splits the first 50 lines into the most columns with a consistent width in at least 80% of rows (parsed with `csv.reader`, so quoted delimiters do not count).
**Alternatives:** `csv.Sniffer`; `chardet`.
**Why:** `csv.Sniffer` guesses wrongly on short files and quoted decimals like `"1,5"`; `chardet` is an extra dependency for little gain on the encodings invoices actually use.

## `xlwt` as a test-only dependency
**Decision:** tests create real `.xls` workbooks with `xlwt`; the application reads them with `xlrd`.
**Alternatives:** check in binary `.xls` fixtures.
**Why:** the fixture content stays visible in the test source. `xlwt` is small and pure Python.
