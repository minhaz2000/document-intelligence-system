"""Job queue interface.

The ``jobs`` table is the source of truth for job state in every mode. Backends differ only in how a
job reaches a worker: ``DBQueue`` workers poll the table; ``RQQueue`` pushes the job id to Redis.
All lifecycle transitions (claim, heartbeat, progress, complete, fail/retry, stale recovery) live
here so both backends share them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.models import Document, DocumentStatus, Job, JobStatus, ProcessingEvent, utcnow
from app.storage.database import session_scope


class JobQueue(ABC):
    """Shared job lifecycle + backend-specific dispatch."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        max_attempts: int = 3,
        retry_base_seconds: float = 5.0,
        stale_seconds: int = 300,
    ) -> None:
        self.session_factory = session_factory
        self.max_attempts = max_attempts
        self.retry_base_seconds = retry_base_seconds
        self.stale_seconds = stale_seconds

    # --- backend-specific -------------------------------------------------------------------

    @abstractmethod
    def dispatch(self, job_id: str) -> None:
        """Make the job visible to workers (no-op for the DB queue)."""

    @abstractmethod
    def claim_next(self, worker_id: str) -> Job | None:
        """Atomically claim the next runnable job, or return None."""

    # --- shared lifecycle ------------------------------------------------------------------

    def enqueue(self, session: Session, document_id: str, kind: str = "process_document") -> Job:
        """Create a QUEUED job in the caller's session. Call ``dispatch`` after the session commits."""
        job = Job(document_id=document_id, kind=kind, max_attempts=self.max_attempts, available_at=utcnow())
        session.add(job)
        session.flush()
        session.add(ProcessingEvent(document_id=document_id, job_id=job.id, event_type="job_queued", message=f"Job {kind} queued"))
        return job

    def claim(self, job_id: str, worker_id: str) -> Job | None:
        """Atomically move job ``job_id`` from QUEUED to RUNNING. Returns None if someone else won."""
        now = utcnow()
        with session_scope(self.session_factory) as session:
            result = session.execute(
                update(Job)
                .where(Job.id == job_id, Job.status == JobStatus.QUEUED)
                .values(
                    status=JobStatus.RUNNING,
                    worker_id=worker_id,
                    attempts=Job.attempts + 1,
                    started_at=now,
                    heartbeat_at=now,
                    finished_at=None,
                )
            )
            if result.rowcount != 1:
                return None
            job = session.get(Job, job_id)
            assert job is not None
            session.add(ProcessingEvent(document_id=job.document_id, job_id=job.id, event_type="job_started", message=f"Attempt {job.attempts} started by {worker_id}"))
            return job

    def heartbeat(self, job_id: str, progress: float | None = None) -> None:
        """Refresh the heartbeat and optionally update job and document progress (0..1)."""
        values: dict[str, object] = {"heartbeat_at": utcnow()}
        if progress is not None:
            values["progress"] = max(0.0, min(1.0, progress))
        with session_scope(self.session_factory) as session:
            session.execute(update(Job).where(Job.id == job_id).values(**values))
            if progress is not None:
                job = session.get(Job, job_id)
                if job is not None:
                    session.execute(update(Document).where(Document.id == job.document_id).values(progress=values["progress"]))

    def complete(self, job_id: str) -> None:
        """Mark a running job SUCCEEDED."""
        with session_scope(self.session_factory) as session:
            job = session.get(Job, job_id)
            if job is None:
                return
            job.status = JobStatus.SUCCEEDED
            job.progress = 1.0
            job.finished_at = utcnow()
            job.last_error = None
            session.add(ProcessingEvent(document_id=job.document_id, job_id=job.id, event_type="job_succeeded", message="Job finished"))

    def fail(self, job_id: str, error: str, retryable: bool = True) -> JobStatus:
        """Record a failed attempt. Re-queue with exponential backoff while attempts remain,
        otherwise mark FAILED. The document follows: QUEUED on retry, FAILED with ``error`` as its
        ``error_message`` when no attempt is left. Returns the job's new status."""
        retry = False
        with session_scope(self.session_factory) as session:
            job = session.get(Job, job_id)
            if job is None:
                return JobStatus.FAILED
            job.last_error = error
            job.worker_id = None
            document = session.get(Document, job.document_id)
            if retryable and job.attempts < job.max_attempts:
                delay = self.retry_base_seconds * (2 ** max(0, job.attempts - 1))
                job.status = JobStatus.QUEUED
                job.available_at = utcnow() + timedelta(seconds=delay)
                session.add(ProcessingEvent(document_id=job.document_id, job_id=job.id, event_type="job_retry_scheduled", message=f"Attempt {job.attempts} failed: {error}. Retrying in {delay:.0f}s", data={"attempt": job.attempts, "delay_seconds": delay}))
                retry = True
                if document is not None:
                    document.status = DocumentStatus.QUEUED
            else:
                job.status = JobStatus.FAILED
                job.finished_at = utcnow()
                if document is not None:
                    document.status = DocumentStatus.FAILED
                    document.error_message = error
                session.add(ProcessingEvent(document_id=job.document_id, job_id=job.id, event_type="job_failed", message=f"Job failed after {job.attempts} attempt(s): {error}"))
            status = job.status
        if retry:
            self.dispatch(job_id)
        return status

    def recover_stale(self) -> list[str]:
        """Treat RUNNING jobs whose heartbeat is older than ``stale_seconds`` as failed attempts.
        Returns the ids of the jobs that were recovered."""
        cutoff = utcnow() - timedelta(seconds=self.stale_seconds)
        with session_scope(self.session_factory) as session:
            stale_ids = list(session.scalars(select(Job.id).where(Job.status == JobStatus.RUNNING, Job.heartbeat_at < cutoff)))
        for job_id in stale_ids:
            self.fail(job_id, "Worker heartbeat lost (stale job)")
        return stale_ids
