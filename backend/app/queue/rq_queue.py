"""Redis + RQ queue for production mode. Job state still lives in the ``jobs`` table;
Redis only carries job ids to RQ workers, which call ``app.worker.run_job(job_id)``."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session, sessionmaker

from app.models import Job, utcnow
from app.queue.base import JobQueue

RQ_QUEUE_NAME = "documents"
RQ_TASK = "app.worker.run_job"


class RQQueue(JobQueue):
    """Production queue. Requires the ``redis`` and ``rq`` packages (requirements-prod.txt)."""

    def __init__(self, session_factory: sessionmaker[Session], redis_url: str, **kwargs: object) -> None:
        super().__init__(session_factory, **kwargs)  # type: ignore[arg-type]
        from redis import Redis  # imported lazily: not needed in local mode
        from rq import Queue

        self._queue = Queue(RQ_QUEUE_NAME, connection=Redis.from_url(redis_url))

    def dispatch(self, job_id: str) -> None:
        """Push the job id to Redis, honouring the job's ``available_at`` (retry backoff)."""
        with self.session_factory() as session:
            job = session.get(Job, job_id)
            delay = (job.available_at - utcnow()) if job is not None else timedelta(0)
        if delay.total_seconds() > 0:
            self._queue.enqueue_in(delay, RQ_TASK, job_id)
        else:
            self._queue.enqueue(RQ_TASK, job_id)

    def claim_next(self, worker_id: str) -> Job | None:
        """RQ workers receive job ids from Redis, so there is nothing to poll."""
        return None
