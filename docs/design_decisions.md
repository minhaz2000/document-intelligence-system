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
