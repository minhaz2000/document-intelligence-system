# Database schema

The tables are defined once in [`backend/app/models.py`](../backend/app/models.py) (SQLAlchemy 2.x) and
created by `init_db` on SQLite (local default) and PostgreSQL (production mode). There are no
migrations yet: after a schema change, delete `backend/var/app.db` and it is recreated on the next start.

Conventions:

- Exposed resources (`documents`, `jobs`, `invoices`) use string UUID keys; internal rows use integer keys.
- Money is `Numeric(18,2)`, quantities and unit prices `Numeric(18,4)`, read as Python `Decimal`.
- Timestamps are naive UTC.
- Enums (`status`) are stored as strings, not native database enums, so both backends behave the same.

## Entity-relationship diagram

```mermaid
erDiagram
    documents ||--o{ pages : "has"
    documents ||--o{ jobs : "processed by"
    documents ||--o{ processing_events : "logs"
    documents ||--o{ invoices : "contains"
    documents ||--o{ validation_issues : "has (document-level when invoice_id is null)"
    documents ||--o{ corrections : "audit trail"
    documents ||--o{ embeddings : "has"
    documents ||--o{ search_texts : "has"
    jobs |o--o{ processing_events : "emitted during"
    invoices ||--o{ line_items : "has"
    invoices |o--o{ validation_issues : "has"
    invoices |o--o{ corrections : "corrected by (SET NULL on reprocess)"
    invoices |o--o{ embeddings : "embedded as"
    invoices ||--|| search_texts : "indexed as"

    documents {
        string id PK "UUID"
        string original_filename
        string stored_path
        string file_type "pdf, jpg, png, tiff, xlsx, xls, csv"
        string mime_type
        int size_bytes
        string sha256 "indexed, exact-duplicate detection"
        string status "QUEUED, PROCESSING, COMPLETED, FAILED (indexed)"
        text error_message
        bool needs_review "indexed"
        int page_count
        float progress "0..1"
        datetime created_at
        datetime updated_at
    }
    pages {
        int id PK
        string document_id FK
        int page_number "unique with document_id"
        text text
        string method "text, ocr, spreadsheet"
        float ocr_confidence
        int char_count
    }
    jobs {
        string id PK "UUID"
        string document_id FK
        string kind "process_document"
        string status "QUEUED, RUNNING, SUCCEEDED, FAILED (indexed)"
        int attempts
        int max_attempts
        float progress
        string worker_id
        text last_error
        datetime available_at "indexed, retry backoff"
        datetime heartbeat_at "stale-job detection"
        datetime started_at
        datetime finished_at
        datetime created_at
    }
    processing_events {
        int id PK
        string document_id FK
        string job_id FK "nullable, SET NULL"
        string event_type
        text message
        json data
        datetime created_at
    }
    invoices {
        string id PK "UUID"
        string document_id FK
        int segment_index
        int page_start
        int page_end
        string source_ref "e.g. sheet and rows"
        string invoice_number
        date invoice_date "indexed"
        string supplier_name
        string supplier_norm "indexed with invoice_number"
        string customer_name
        decimal subtotal
        decimal tax
        decimal total "indexed"
        string currency "ISO 4217"
        json field_confidence
        json field_source "llm, rules, spreadsheet, manual"
        string extraction_method "llm, rules, spreadsheet"
        bool needs_review "indexed"
        datetime created_at
        datetime updated_at
    }
    line_items {
        int id PK
        string invoice_id FK
        int position
        text description
        decimal quantity
        decimal unit_price
        decimal amount
    }
    validation_issues {
        int id PK
        string document_id FK
        string invoice_id FK "nullable"
        string code "indexed"
        string severity "error, warning"
        string stage "extraction, validation, duplicates"
        string field
        text message
        text expected
        text actual
        datetime created_at
    }
    corrections {
        int id PK
        string document_id FK
        string invoice_id FK "nullable, SET NULL"
        int segment_index "re-links after reprocessing"
        string source_ref
        string field
        text old_value
        text new_value
        datetime created_at
    }
    embeddings {
        int id PK
        string document_id FK
        string invoice_id FK "nullable"
        int segment_index
        string model "indexed"
        int dim
        blob vector "float32 bytes"
        string content_hash
        datetime created_at
    }
    search_texts {
        int id PK
        string invoice_id FK "unique"
        string document_id FK
        text fields "number, parties, line descriptions"
        text body "segment page text"
    }
```

All foreign keys cascade on delete except `processing_events.job_id` and `corrections.invoice_id`
(`SET NULL`). Corrections deliberately outlive invoice rows: reprocessing deletes and re-creates a
document's invoices, and each correction is re-linked to the new invoice with the same
`segment_index` / `source_ref` and applied again.

## Indexes

| Table | Index | Used for |
|---|---|---|
| documents | `status`, `sha256`, `needs_review` | list filters, DUPLICATE_FILE |
| jobs | `status`, `available_at`, `document_id` | atomic claim of the next runnable job |
| invoices | `(supplier_norm, invoice_number)` | DUPLICATE_INVOICE |
| invoices | `invoice_date`, `total`, `needs_review` | date / amount / review filters |
| validation_issues | `code`, `document_id`, `invoice_id` | results, review |
| embeddings | `model`, `invoice_id` | semantic search (vectors of one model only) |
| pages | unique `(document_id, page_number)` | text per page |

## Search structures (created by `app.search.ensure_search_schema`)

These are not ORM models; they are created next to the tables for the active database.

| Backend | Keyword search | Vector search |
|---|---|---|
| SQLite (local, tested) | FTS5 virtual table `search_fts(fields, body)`, external content `search_texts`, tokenizer `unicode61 remove_diacritics 2`, kept in sync by insert/update/delete triggers; ranked with `bm25` | float32 blobs in `embeddings`, cosine similarity in numpy |
| PostgreSQL (production mode, **not run**) | GIN index `ix_search_texts_tsv` on `to_tsvector('simple', fields || ' ' || body)` | `CREATE EXTENSION vector`; mirror table `embedding_vectors(embedding_id PK -> embeddings.id, invoice_id, model, vec vector)`, ranked with `<=>` cosine distance |

The `embeddings` table keeps the float32 bytes in both modes, so the vectors are portable between them.
