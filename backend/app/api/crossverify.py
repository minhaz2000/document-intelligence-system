"""Cross-verification endpoint: compare the invoices of two documents."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import Settings
from app.deps import get_app_settings, get_session
from app.errors import AppError
from app.schemas import CrossVerifyRequest, CrossVerifyResult
from app.validation.crossverify import cross_verify_documents

router = APIRouter(tags=["cross-verify"])


@router.post("/cross-verify", response_model=CrossVerifyResult)
def cross_verify(body: CrossVerifyRequest, session: Session = Depends(get_session), settings: Settings = Depends(get_app_settings)) -> CrossVerifyResult:
    """Match invoices of document A and B by invoice number and report field-level differences."""
    try:
        return cross_verify_documents(session, body.document_a, body.document_b, Decimal(str(settings.validation_tolerance)))
    except LookupError as exc:
        raise AppError(404, "NOT_FOUND", str(exc)) from exc
