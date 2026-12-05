"""Background worker: claims jobs, runs the document pipeline, retries transient failures.

Local mode (``QUEUE_BACKEND=db``)::

    python -m app.worker            # poll forever
    python -m app.worker --once     # process whatever is runnable now, then exit

Production mode (``QUEUE_BACKEND=rq``) starts an RQ worker on the ``documents`` queue; RQ calls
``run_job(job_id)`` for each job id pushed by the API.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.ingestion import IngestionError
from app.models import Job, JobStatus, ProcessingEvent
from app.pipeline import DocumentNotFoundError, DocumentProcessor
from app.queue import JobQueue, build_queue
from app.storage.database import init_db, make_engine, make_session_factory, session_scope

logger = logging.getLogger("app.worker")


def default_worker_id() -> str:
    """``host:pid`` identifies a worker process in job rows and events."""
    return f"{socket.gethostname()}:{os.getpid()}"


class Worker:
    """Claims jobs from a ``JobQueue`` and runs them with a ``DocumentProcessor``."""

    def __init__(
        self,
        queue: JobQueue,
        processor: DocumentProcessor,
        session_factory: sessionmaker[Session],
        worker_id: str | None = None,
        poll_interval: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.queue = queue
        self.processor = processor
        self.session_factory = session_factory
        self.worker_id = worker_id or default_worker_id()
        self.poll_interval = poll_interval
        self.sleep = sleep

    def _log_error(self, job: Job, event_type: str, message: str, data: dict[str, object]) -> None:
        with session_scope(self.session_factory) as session:
            session.add(ProcessingEvent(document_id=job.document_id, job_id=job.id, event_type=event_type, message=message, data=data))

    def run_job(self, job: Job) -> JobStatus:
        """Process a claimed job. File problems fail permanently; anything else is retried with backoff
        until the job's attempts are used up. Never raises."""
        try:
            self.processor.process(job.document_id, job.id, lambda progress: self.queue.heartbeat(job.id, progress))
        except IngestionError as exc:
            self._log_error(job, "ingestion_error", str(exc), {"code": exc.code})
            return self.queue.fail(job.id, str(exc), retryable=False)
        except DocumentNotFoundError as exc:
            return self.queue.fail(job.id, str(exc), retryable=False)
        except Exception as exc:  # noqa: BLE001 - a worker must survive any processing bug
            logger.exception("Job %s failed", job.id)
            message = f"Unexpected error: {type(exc).__name__}: {exc}"
            self._log_error(job, "processing_error", message, {"exception": type(exc).__name__, "attempt": job.attempts})
            return self.queue.fail(job.id, message, retryable=True)
        self.queue.complete(job.id)
        return JobStatus.SUCCEEDED

    def run_once(self) -> bool:
        """Recover stale jobs, then claim and run one job. Returns False when nothing was runnable."""
        recovered = self.queue.recover_stale()
        if recovered:
            logger.warning("Recovered %d stale job(s): %s", len(recovered), ", ".join(recovered))
        job = self.queue.claim_next(self.worker_id)
        if job is None:
            return False
        logger.info("Claimed job %s (document %s, attempt %d)", job.id, job.document_id, job.attempts)
        status = self.run_job(job)
        logger.info("Job %s -> %s", job.id, status.value)
        return True

    def run_until_idle(self) -> int:
        """Run jobs until none is runnable right now. Returns how many were run."""
        count = 0
        while self.run_once():
            count += 1
        return count

    def run_forever(self, stop: threading.Event) -> None:
        """Poll for jobs until ``stop`` is set."""
        logger.info("Worker %s polling every %.1fs", self.worker_id, self.poll_interval)
        while not stop.is_set():
            if not self.run_once():
                stop.wait(self.poll_interval)


def build_worker(settings: Settings) -> Worker:
    """Wire engine, queue and processor from settings (creates tables if missing)."""
    engine = make_engine(settings.database_url)
    init_db(engine)
    session_factory = make_session_factory(engine)
    queue = build_queue(settings, session_factory)
    processor = DocumentProcessor(settings, session_factory)
    return Worker(queue, processor, session_factory, poll_interval=settings.worker_poll_interval)


def run_job(job_id: str) -> None:
    """RQ entry point: claim ``job_id`` (skipped if another worker already has it) and run it."""
    worker = build_worker(get_settings())
    worker.queue.recover_stale()
    job = worker.queue.claim(job_id, worker.worker_id)
    if job is not None:
        worker.run_job(job)


def _run_rq_worker(settings: Settings) -> None:
    from redis import Redis  # production-only dependencies
    from rq import Worker as RQWorker

    from app.queue.rq_queue import RQ_QUEUE_NAME

    # The scheduler runs jobs pushed with ``enqueue_in`` (retry backoff); without it they never start.
    RQWorker([RQ_QUEUE_NAME], connection=Redis.from_url(settings.redis_url)).work(with_scheduler=True)


def main() -> None:
    """Command-line entry point (``python -m app.worker``)."""
    parser = argparse.ArgumentParser(description="Document processing worker")
    parser.add_argument("--once", action="store_true", help="process runnable jobs, then exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    if settings.queue_backend == "rq":
        _run_rq_worker(settings)
        return
    worker = build_worker(settings)
    if args.once:
        logger.info("Processed %d job(s)", worker.run_until_idle())
        return
    stop = threading.Event()
    for name in ("SIGINT", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    worker.run_forever(stop)
    logger.info("Worker stopped")


if __name__ == "__main__":
    main()
