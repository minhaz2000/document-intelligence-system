"""Job endpoints: status/progress and bulk reprocessing of failed documents."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.documents import ACTIVE_JOB_STATUSES, queue_reprocess
from app.deps import get_queue, get_session
from app.errors import AppError
from app.models import Document, DocumentStatus, Job
from app.queue import JobQueue
from app.schemas import JobOut, ReprocessFailedResponse, ReprocessResponse

router = APIRouter(tags=["jobs"])


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, session: Session = Depends(get_session)) -> JobOut:
    """Job status, attempts, progress and last error."""
    job = session.get(Job, job_id)
    if job is None:
        raise AppError(404, "NOT_FOUND", f"Job {job_id} not found")
    return JobOut.model_validate(job)


@router.post("/jobs/reprocess-failed", status_code=202, response_model=ReprocessFailedResponse)
def reprocess_failed(session: Session = Depends(get_session), queue: JobQueue = Depends(get_queue)) -> ReprocessFailedResponse:
    """Queue a new job for every FAILED document that has no active job."""
    busy = select(Job.document_id).where(Job.status.in_(ACTIVE_JOB_STATUSES))
    documents = list(session.scalars(select(Document).where(Document.status == DocumentStatus.FAILED, Document.id.not_in(busy)).order_by(Document.created_at)))
    jobs = [queue_reprocess(session, queue, document) for document in documents]
    session.commit()
    for job in jobs:
        queue.dispatch(job.id)
    items = [ReprocessResponse(document_id=d.id, job_id=j.id, status=d.status.value) for d, j in zip(documents, jobs)]
    return ReprocessFailedResponse(items=items, count=len(items))
