"""Job queue backends. Use ``build_queue`` to get the one selected by ``QUEUE_BACKEND``."""

from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.queue.base import JobQueue
from app.queue.db_queue import DBQueue


def build_queue(settings: Settings, session_factory: sessionmaker[Session]) -> JobQueue:
    """Instantiate the queue backend named by ``settings.queue_backend``."""
    options = {
        "max_attempts": settings.job_max_attempts,
        "retry_base_seconds": settings.job_retry_base_seconds,
        "stale_seconds": settings.job_stale_seconds,
    }
    if settings.queue_backend == "rq":
        from app.queue.rq_queue import RQQueue

        return RQQueue(session_factory, settings.redis_url, **options)
    return DBQueue(session_factory, **options)


__all__ = ["JobQueue", "DBQueue", "build_queue"]
