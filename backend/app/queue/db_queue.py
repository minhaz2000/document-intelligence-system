"""DB-backed queue: workers poll the ``jobs`` table. No extra infrastructure needed."""

from __future__ import annotations

from sqlalchemy import select

from app.models import Job, JobStatus, utcnow
from app.queue.base import JobQueue

_CLAIM_RACE_RETRIES = 5


class DBQueue(JobQueue):
    """Local-mode queue backed by the database."""

    def dispatch(self, job_id: str) -> None:
        """The job row itself is the queue entry; nothing to do."""

    def claim_next(self, worker_id: str) -> Job | None:
        """Pick the oldest runnable job and claim it with a conditional UPDATE (safe across processes)."""
        for _ in range(_CLAIM_RACE_RETRIES):
            with self.session_factory() as session:
                job_id = session.scalar(
                    select(Job.id)
                    .where(Job.status == JobStatus.QUEUED, Job.available_at <= utcnow())
                    .order_by(Job.available_at, Job.created_at)
                    .limit(1)
                )
            if job_id is None:
                return None
            job = self.claim(job_id, worker_id)
            if job is not None:
                return job
        return None
