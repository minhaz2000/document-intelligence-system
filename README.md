# AI-Powered Document Intelligence System

Upload invoices (PDF, scanned images, spreadsheets), extract structured data with an LLM plus a
rule-based fallback, validate it, and search it through a REST API and a Next.js UI.

> **Status:** Phase 1 of 8 — scaffold, configuration, database models, storage and queue interfaces,
> health endpoint. Ingestion, extraction, validation, the full API, frontend, evaluation and docs
> follow in later phases. This README is completed in the final phase.

## Quick start (Windows, backend only)

Requires Python 3.11+.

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

## Repository layout (so far)

```
backend/app/
  config.py        settings from env / .env
  models.py        SQLAlchemy models (documents, pages, jobs, processing_events, invoices,
                   line_items, validation_issues, corrections, embeddings)
  storage/         database.py (engine/session, SQLite WAL), files.py (upload storage, SHA-256)
  queue/           base.py (shared job lifecycle), db_queue.py (local), rq_queue.py (Redis/RQ)
  api/health.py    GET /api/v1/health
  errors.py        uniform error JSON
  deps.py          settings + optional X-API-Key auth
backend/tests/     pytest suite
docs/design_decisions.md
```

Design choices are recorded in [docs/design_decisions.md](docs/design_decisions.md).
