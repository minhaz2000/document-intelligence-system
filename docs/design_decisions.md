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

## Segmentation by header keyword + changed invoice number
**Decision:** a page starts a new invoice segment when its first 15 non-empty lines contain an invoice keyword ("Invoice", "Tax Invoice", "Bill No", "Inv") and a labelled invoice number that differs (ignoring case and punctuation) from the current segment's. Pages without a number, or repeating the current one, continue the segment. Segmentation is a generator over the page stream.
**Alternatives:** one invoice per page; asking the LLM where invoices start.
**Why:** multi-page invoices stay together, consecutive invoices split reliably, it costs no API calls and does not hold the document in memory. Known limit: a cover page before the first numbered invoice becomes its own (mostly empty) segment, which validation flags for review.

## LLM output: strings, normalised by us, then grounded
**Decision:** Gemini is called with temperature 0, a system prompt that forbids guessing or computing values, and a JSON schema in which every scalar is `string | null` (amounts as plain decimal strings, dates as ISO). Our code parses amounts to `Decimal` (JSON floats are never used for money), dates and currency codes. Then every scalar and line-item value must be found in the segment text (`grounding.py`): text by normalised substring, numbers against every number in the text under any separator convention, dates against every date written in any supported format, currency by code or symbol. Ungrounded values become null with confidence 0 and an `UNGROUNDED_VALUE` warning.
**Alternatives:** numeric JSON types; trusting the model; fuzzy matching.
**Why:** strings avoid float rounding of money; grounding turns hallucinations (including "helpful" computed totals) into visible, reviewable gaps. Exact-after-normalisation matching was preferred over fuzzy matching so a near-miss OCR correction is reported rather than silently accepted.

## Confidence scores
**Decision:** LLM field confidence is the model's self-reported 0–1 value (0.8 if it gives none); rule values get 0.8 when found next to a label and 0.5 when found by position only (e.g. supplier = first line); spreadsheet cells get 1.0. For OCR'd segments every confidence is multiplied by the lowest page OCR confidence. When the rule extractor finds a different value than the LLM, the LLM's confidence is multiplied by 0.7.
**Alternatives:** token log-probabilities; a calibrated model.
**Why:** simple, explainable signals that push uncertain fields under `LOW_CONFIDENCE_THRESHOLD` (review) instead of hiding them. They are heuristics, not calibrated probabilities, and the evaluation report measures how well they track accuracy.

## Rules as fallback and cross-check
**Decision:** the rule extractor always runs. Without an LLM, or when the LLM fails after retries, its result is used. With an LLM result, rules fill fields the LLM left null (marked `field_source = rules`) and lower confidence where they disagree. Retries use exponential backoff (`LLM_RETRY_BASE_SECONDS * 2^(n-1)`, `LLM_MAX_RETRIES` attempts); HTTP 400/401/403/404 are not retried because repeating them cannot succeed.
**Alternatives:** LLM only; rules only as fallback.
**Why:** the pipeline never stops on an API outage or missing key, and a value the LLM dropped as ungrounded can still be recovered from the text when a label clearly identifies it.

## Long segments are chunked
**Decision:** segment text over `LLM_MAX_CHUNK_CHARS` (default 30 000, roughly 7–8k tokens) is split on line boundaries into several calls; per field the most confident value wins (header fields prefer earlier chunks, money fields later chunks, where totals usually are) and line items are concatenated.
**Alternatives:** send the whole segment; summarise first.
**Why:** bounded request size and cost per call, while a multi-page invoice's header and totals are still both seen.

## Ambiguous numeric dates read day-first
**Decision:** `03/04/2026` is 3 April 2026 unless only the month-first reading is valid (`12/25/2026`). Grounding accepts either reading.
**Alternatives:** month-first; configurable locale.
**Why:** the target market (Bangladesh) and EUR suppliers write day-first. The prompt tells the model the same rule so LLM and rules agree.

## `$` read as USD
**Decision:** currency is taken from an ISO code in the text, else from an unambiguous symbol/word (`৳`/`Tk`/`Taka` → BDT, `€` → EUR, `£` → GBP); a bare `$` maps to USD. With no code or symbol, currency is null.
**Alternatives:** leave `$` null.
**Why:** the dataset's dollar invoices are USD; the choice is documented because `$` is ambiguous in general (AUD, CAD, ...).

## Gemini model names
**Decision:** `.env.example` sets `LLM_MODEL=gemini-3.5-flash-lite` and `EMBEDDING_MODEL=gemini-embedding-001`; the code reads names only from settings. On 2026-12-05 (google-genai 3.7.0) the API rejected `gemini-2.5-flash` with 404 "no longer available to new users" and recommended `gemini-3.5-flash-lite`; a probe call succeeded with it in ~2 s, with `gemini-3.5-flash` in ~25 s, while `gemini-3.8-flash` returned 503 (high demand). Both embedding models returned 3072-dim vectors. The opt-in live smoke test passes with these defaults.
**Alternatives:** hardcode a model; use the newest/largest flash model.
**Why:** a model that is actually available to this key, fast and cheap enough for per-invoice calls; switching models is a one-line `.env` edit.

## Arithmetic checks only on complete data
**Decision:** LINE_ITEM_MISMATCH needs quantity, unit price and amount; SUBTOTAL_MISMATCH needs a subtotal and every line amount; TOTAL_MISMATCH needs subtotal, tax and total. Missing required values are reported once as MISSING_FIELD. Quantity × unit price is rounded half-up to cents before comparing, and every comparison uses `VALIDATION_TOLERANCE`.
**Alternatives:** treat a missing tax as 0; compare totals against computed values.
**Why:** a missing value is an extraction gap, not proof of an arithmetic error. Reporting it as a mismatch would double-count it and inflate false positives in the evaluation.

## Number and date sanity rules
**Decision:** subtotal, tax, total and quantities must not be negative; line amounts and unit prices may be (discount lines). Any amount above `VALIDATION_MAX_AMOUNT` (default 10^12) is INVALID_NUMBER. An invoice date more than one day in the future is INVALID_DATE (the day of slack covers Dhaka vs. UTC). Unparseable dates and numbers are reported earlier, during extraction, because by validation time the value is already null.
**Alternatives:** reject all negatives; no future-date slack.
**Why:** catches planted and OCR errors without flagging legitimate discounts or same-day invoices from another time zone.

## needs_review and severities
**Decision:** MISSING_FIELD, INVALID_*, *_MISMATCH, DUPLICATE_* and NO_INVOICE_FOUND are errors. UNGROUNDED_VALUE and LOW_CONFIDENCE are warnings. An invoice needs review if it has any error, or a LOW_CONFIDENCE warning on a required field. A document needs review if any of its invoices does or it has a document-level error. Manually corrected fields are never reported as low confidence.
**Alternatives:** warnings also trigger review.
**Why:** this is what the spec describes, and it keeps the review queue focused. A low-confidence customer name alone does not block payment, but a low-confidence total does.

## Duplicates: only the later record is flagged
**Decision:** DUPLICATE_FILE is a document-level issue when an earlier-uploaded document has the same SHA-256. DUPLICATE_INVOICE is raised when an earlier document, or an earlier segment of the same document, has the same normalised supplier (case/punctuation folded, legal suffixes such as Ltd/Limited/Inc dropped) and the same invoice number. "Earlier" uses document upload time, not processing time. Duplicate files are still processed.
**Alternatives:** flag both copies; reject duplicate uploads at the API.
**Why:** the original stays clean and the copy points to it (`actual` holds the original's id). Reprocessing the original never flags it against its later copy. Processing duplicates anyway still gives the reviewer the extracted data to compare.

## Validation issues carry a stage
**Decision:** each issue has `stage` = `extraction` | `validation` | `duplicates`. Re-validation (after a manual correction or reprocess) recomputes validation and duplicate issues. It keeps extraction issues such as UNGROUNDED_VALUE, except for fields a person has since corrected.
**Alternatives:** recompute everything; store only the latest run.
**Why:** grounding needs the source text and the LLM output, which the stored invoice no longer has. Keeping those issues preserves the warning until a person resolves it.

## Cross-verification by invoice number
**Decision:** invoices of two documents are matched by invoice number reduced to letters and digits (`INV-0042` = `inv 0042`); repeated numbers are paired in document order. Matched pairs are compared on every scalar field (amounts within tolerance, text after normalisation, null vs. value counts as a difference). Line items are compared by count and by the sum of their amounts. Unmatched invoices are listed for each side.
**Alternatives:** fuzzy matching on supplier + date + total; line-by-line comparison.
**Why:** the invoice number is the stable business key across a PDF and its Excel export. Line descriptions are rarely worded or ordered identically across sources, so count and sum show real discrepancies without noise.

## Pipeline streams pages and commits per page
**Decision:** the worker saves and commits each page as soon as it is read, then reports progress (95% is split across pages, the rest is final bookkeeping). The segmenter consumes this stream, and each invoice is extracted, validated, indexed and committed as soon as its segment closes. Reprocessing first deletes the document's previous pages, invoices, issues, search texts and embeddings, but never its corrections (see below).
**Alternatives:** one transaction per document.
**Why:** constant memory and short SQLite write locks for ~1000-page PDFs, and the API can show text and progress while processing runs.

## Manual corrections survive reprocessing
**Decision:** every `PATCH /invoices/{id}` stores one `corrections` row per field (old and new value) and is never deleted while the document exists. A correction row carries its `document_id`, `segment_index` and `source_ref` (`pages 3-4`, `Sheet1!row 7`); its `invoice_id` is `ON DELETE SET NULL`. When reprocessing deletes the old invoice rows, the corrections are only unlinked. After each invoice is re-extracted, the pipeline finds corrections with the same document, segment index and source reference, re-links all of them to the new invoice, applies the latest value per field (`field_source = manual`, confidence 1.0) before validation, and logs a `corrections_reapplied` event. Corrections whose segment no longer exists (for example after OCR changes the segmentation) stay unlinked for audit and are reported in a `corrections_not_reapplied` event.
**Alternatives:** delete corrections on reprocess; match the new invoice by invoice number.
**Why:** a reviewer's work must not disappear when someone reprocesses a document, and the audit trail must stay complete. Segment index plus source reference identifies the same part of the same file across runs. The invoice number is itself a correctable, extracted value, so it is not a reliable key. Requiring the source reference to match as well means a correction is never applied to a different part of the document.

## Worker failure handling
**Decision:** `IngestionError` (corrupted, encrypted, empty, mismatched type, OCR unavailable for an image) and a missing document fail the job at once. Any other exception is logged as a `processing_error` event and retried with exponential backoff up to `JOB_MAX_ATTEMPTS`. `JobQueue.fail` moves the document to QUEUED on retry, or to FAILED with the error as `error_message` when no attempt is left. Each poll first recovers stale RUNNING jobs. Heartbeats are sent per page and per invoice.
**Alternatives:** a heartbeat thread; retry everything.
**Why:** the worker never crashes on bad input, and the document status always matches the job. A per-page heartbeat is enough: the longest step between heartbeats (one LLM call with its retries, about 3 min) is shorter than `JOB_STALE_SECONDS` (5 min).

## Embeddings: Gemini when keyed, hashing fallback always
**Decision:** the worker stores two vectors per invoice: one from a pure-numpy hashing vectorizer (signed feature hashing of words, word bigrams and character trigrams, 2048 dims, always available) and, when `GEMINI_API_KEY` and `EMBEDDING_MODEL` are set, one from Gemini (`output_dimensionality = EMBEDDING_DIM`, default 768, task type `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`). The model id stored with each vector includes the size (`gemini-embedding-001@768`, `hashing-v1-2048`), and search only compares vectors with the same id. Semantic search uses Gemini if vectors exist for it and the query embeds successfully, and falls back to hashing otherwise. An embedding failure in the worker logs an `embedding_failed` event; the document still completes. The text embedded is the key invoice fields plus the first 6000 characters of the segment text. A live call on 2026-12-05 returned 768-dim vectors in about 1 s, and the opt-in live test checks that related text ranks higher.
**Alternatives:** local sentence-transformers (ruled out: no PyTorch on this machine); Gemini only; 3072 dims.
**Why:** semantic search keeps working offline, during a Gemini outage, and for documents processed before a key was added. 768 dims keep storage at 3 KB per vector and stay under pgvector's 2000-dim index limit. Gemini's quality is only slightly lower at 768 than at 3072 dims. Vectors from different models or sizes are never mixed.

## Search unit is the invoice; keyword index via FTS5 / tsvector
**Decision:** search returns invoices (with their document). Each invoice has one `search_texts` row: `fields` (number, supplier, customer, currency, date, total, line descriptions) and `body` (its segment's page text; empty for spreadsheet rows, whose sheet text would otherwise match every row). SQLite indexes it with an FTS5 external-content table kept in sync by triggers, which also fire on the FK cascade when reprocessing deletes invoices. Ranking is BM25 with `fields` weighted 4× `body`, and results include a `snippet()` marked with « ». PostgreSQL uses a GIN index on `to_tsvector('simple', fields || ' ' || body)` with `ts_rank` / `ts_headline`. User input is reduced to `\w+` tokens before it reaches FTS syntax. Each whitespace-separated term becomes a phrase (`INV-2024-0042` → `"inv 2024 0042"`) and terms are OR-ed.
**Alternatives:** index pages instead of invoices; AND semantics; pass the query through as FTS syntax.
**Why:** users look for invoices, and filters (supplier, date, amount) live on invoices. OR plus BM25 still ranks the documents with the most matched terms first while tolerating extra words. Sanitising the input means no query can raise an FTS syntax error or inject operators.

## Hybrid search with reciprocal rank fusion
**Decision:** hybrid mode takes the top max(3 × limit, 50) results from the keyword and semantic searches and ranks them by RRF: score = Σ 1/(60 + rank). Each hit reports its keyword and semantic rank. Structured filters (status, needs_review, file type, supplier, invoice date range, total range) are a SQL subquery of invoice ids that restricts both searches.
**Alternatives:** weighted sum of normalised scores.
**Why:** BM25 and cosine scores are on unrelated scales. RRF needs no tuning or normalisation and is robust when one list is empty.

## Query embedding runs in the request
**Decision:** documents are embedded only by the worker. The search request embeds the query text itself: one short Gemini call, or a few microseconds of hashing.
**Alternatives:** queue search requests.
**Why:** a query must be embedded to search at all, and a single short call is not the heavy per-document work the spec keeps out of request threads. If the call fails, hashing answers instead.

## Corrections update the keyword index, not the vectors
**Decision:** after a correction the invoice's `search_texts.fields` row is rewritten in the request (cheap, so the corrected value is searchable at once). Its vectors are rebuilt on the next reprocess, which also re-applies the correction.
**Alternatives:** re-embed in the request; queue an embedding job.
**Why:** keeps Gemini calls out of request threads without adding a second job type. Field corrections change little of the embedded text, which is mostly the segment's page text.

## Upload checks before queueing
**Decision:** `POST /documents` streams each file to storage (size limit, SHA-256) and checks its type by magic bytes before queueing. Empty or oversized files are not stored and are reported as `REJECTED`. An unsupported, mismatched, corrupted-signature or encrypted file is stored as a `FAILED` document with the specific error message and no job. Valid files are `QUEUED`. The response has one entry per file and status 202. Only when no file was accepted at all does it return 400 (413 if every file was too large) in the standard error envelope. Corrupted content that only shows up while parsing (e.g. a broken PDF body) fails in the worker, without retry.
**Alternatives:** check types only in the worker; reject the whole request on one bad file.
**Why:** the user sees immediately which file was wrong and why, without a wasted job. One bad file never blocks the others in a multi-file upload.

## Reprocess and correction concurrency
**Decision:** `POST /documents/{id}/reprocess` returns 409 if the document already has a QUEUED or RUNNING job. `POST /jobs/reprocess-failed` re-queues every FAILED document without an active job. `PATCH /invoices/{id}` returns 409 while the document has an active job.
**Alternatives:** allow parallel jobs; queue corrections.
**Why:** a running job deletes and rebuilds the invoice rows, so editing or reprocessing at the same time could edit a row that is about to vanish. A 409 tells the client to retry once the job has finished.

## PostgreSQL search paths are written but not run
**Decision:** `PostgresKeywordIndex` and `PgVectorStore` (`CREATE EXTENSION vector`, an `embedding_vectors` mirror table with an untyped `vector` column, `<=>` cosine distance) are selected automatically when `DATABASE_URL` is PostgreSQL. The `embeddings` table keeps the float32 bytes in every mode.
**Alternatives:** numpy search on PostgreSQL too.
**Why:** the spec asks for tsvector + pgvector in production mode. This machine cannot run PostgreSQL (no Docker), so these classes have not been executed. The tests cover the shared logic and the SQLite implementations; of the PostgreSQL code only the tsquery builder is unit-tested.

## Synthetic dataset: one page model, printed once per carrier
**Decision:** `scripts/generate_dataset.py` builds each invoice as data, which is the ground truth. It lays the invoice out once as a page model (strings plus rules) in one of three templates, then prints that model to a digital PDF (text layer), a rasterised scan (scanned PDF, JPG, PNG, multi-frame TIFF) at one of four noise levels, or a spreadsheet row. Each line item is drawn exactly once: template A draws grid lines around the item rows so pdfplumber detects a table, and adds no second copy. Ground truth is what the document prints, so an omitted field is `null`. Expected validation issues are derived from the printed values, and a unit test checks them against `validate_invoice`.
**Alternatives:** separate PDF and image templates; a real invoice corpus.
**Why:** every carrier shows the same content, so differences between file types and noise levels come from ingestion, not from layout. No suitable labelled corpus fits the time and disk limits.

## Evaluation runs the real API and worker
**Decision:** `scripts/evaluate.py` uploads every file through `POST /api/v1/documents` (FastAPI test client, fresh SQLite under `backend/var/eval/<mode>`), in ground-truth order so duplicates are detected against their originals. It then runs the worker one job at a time, timing each, and reads results back through the API. Invoices are matched to ground truth by invoice number, then by order. Fields count as correct on an exact match after normalisation (amounts within 0.01); a line item counts only if all four of its values match. Issue detection is scored only for codes whose ground truth is known by construction. LOW_CONFIDENCE and UNGROUNDED_VALUE are counted but not scored. `rules` mode removes the Gemini key; `llm` mode uses `.env`.
**Alternatives:** call extractors directly on files; score issues by code only.
**Why:** the numbers then cover detection, OCR, segmentation, grounding, validation and duplicates exactly as deployed. The report, JSON and README table are all written by the script, so no number is typed by hand.

## Frontend: client components, polling, one request per uploaded file
**Decision:** every page is a client component that calls the REST API directly from the browser (`frontend/lib/api.ts`, typed after `schemas.py`). Lists and the detail page poll every 2 s only while something is QUEUED or PROCESSING, and a new poll starts only after the previous one finished. The Upload page sends each file in its own `POST /documents` so each file shows its own state and error. Amounts stay strings end to end and are only grouped with commas for display. A correction sends only the changed fields; an empty input clears a value (`null`). The only dependencies are `next`, `react` and `react-dom` (plus TypeScript types).
**Alternatives:** server components or a Next.js proxy route; server-sent events or WebSockets for progress; one multipart request for all files; a UI kit or data-fetching library.
**Why:** the API already does all the work and allows the UI's origin via CORS, so a proxy adds nothing. Polling is what the spec asks for and needs no server changes. Separate requests give per-file feedback at the cost of a few extra requests. Strings avoid float rounding of money in the browser. Few dependencies keep the install small on a machine with little free disk.

## docker-compose written but not run
**Decision:** `docker-compose.yml` defines postgres (`pgvector/pgvector:pg16`), redis, api, worker and web. API and worker share one backend image (`backend/Dockerfile`: Python 3.12 slim + Debian's Tesseract) and one uploads volume; the worker starts after the API is healthy because the API creates the tables. `NEXT_PUBLIC_API_URL` is a build argument of the web image, pointing at `localhost:8000`, because the browser, not the web container, calls the API. `.env` is read when present for the Gemini settings; compose `environment` overrides the database, queue, upload and Tesseract settings.
**Alternatives:** a separate migration/init service; a Next.js proxy so the browser only talks to the web container.
**Why:** this machine has no Docker and too little disk to install it, so the file could not be run. It is kept small and follows the documented images and settings so that it is easy to check; the README says plainly that it is untested.

## RQ worker runs with its scheduler
**Decision:** in production mode `python -m app.worker` starts the RQ worker with `with_scheduler=True`.
**Alternatives:** RQ's own `Retry`; re-dispatch retries immediately.
**Why:** a failed job is re-dispatched with `enqueue_in` to honour the backoff in `jobs.available_at`, and RQ only runs delayed jobs when a worker runs the scheduler. Found while writing docker-compose; like the rest of the RQ path it has not been run against a real Redis.

## Walkthrough uses only committed samples
**Decision:** `data/samples/` also holds three unchanged generator files: `bad_truncated.pdf` (667 bytes), `g015_jpg_clean.jpg` (clean scan, 162 KB) and `g021_png_medium.png` (medium noise, 3.2 MB), so the recorded demo (`docs/walkthrough_script.md`) works from a fresh clone without generating the dataset. Duplicate detection and cross-verification are shown by uploading `g047_digital.pdf` twice. The noisy PNG was kept although it is large: re-encoding it smaller would make it differ from the file the evaluation measured, and it shows an OCR misread being caught by validation.
**Alternatives:** generate the dataset before recording; a medium-noise JPG (smaller, but with Gemini the evaluation found no field errors in it, so it shows no misread); re-compressing the PNG.
**Why:** the demo needs a broken file to show graceful failure and scanned images to show OCR, and the generated files are git-ignored. The steps and outcomes in the script were checked by running the same upload order against a fresh database in both rules and Gemini mode.
