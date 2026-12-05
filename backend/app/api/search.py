"""Search endpoint: keyword, semantic or hybrid, with structured filters."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.deps import get_search, get_session
from app.models import DocumentStatus
from app.schemas import DocumentStatusName, SearchMode, SearchResponse
from app.search import SearchService
from app.search.service import InvoiceFilters

router = APIRouter(tags=["search"])


@router.get("/search", response_model=SearchResponse)
def search(
    q: str = Query(min_length=1, max_length=500, description="Search text"),
    mode: SearchMode = Query(default="hybrid", description="keyword (full text), semantic (embeddings) or hybrid (rank fusion)"),
    status: DocumentStatusName | None = None,
    needs_review: bool | None = Query(default=None, description="Only invoices that do / do not need review"),
    file_type: str | None = None,
    supplier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_session),
    service: SearchService = Depends(get_search),
) -> SearchResponse:
    """Find invoices by text. The query is embedded in the request (one short call when Gemini is
    configured, falling back to the offline hashing model); documents are embedded by the worker."""
    filters = InvoiceFilters(
        status=DocumentStatus(status) if status else None,
        needs_review=needs_review,
        file_type=file_type,
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
        amount_min=amount_min,
        amount_max=amount_max,
    )
    return service.search(session, q, mode, filters, limit)
