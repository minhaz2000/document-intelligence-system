"""DB-backed job queue: enqueue, atomic claim, heartbeat/progress, retries with backoff, stale recovery."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Document, Job, JobStatus, ProcessingEvent, utcnow
from app.queue import DBQueue, build_queue


def _queue(factory: sessionmaker[Session], **kwargs: object) -> DBQueue:
    options = {"max_attempts": 3, "retry_base_seconds": 0, "stale_seconds": 60}
    options.update(kwargs)
    return DBQueue(factory, **options)  # type: ignore[arg-type]


def _enqueue(factory: sessionmaker[Session], queue: DBQueue) -> str:
    with factory() as session:
        doc = Document(original_filename="a.pdf", stored_path="k", size_bytes=1, sha256="0" * 64)
        session.add(doc)
        session.flush()
        job = queue.enqueue(session, doc.id)
        session.commit()
        queue.dispatch(job.id)
        return job.id


def _job(factory: sessionmaker[Session], job_id: str) -> Job:
    with factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        return job


def test_build_queue_selects_db_backend(settings: Settings, session_factory: sessionmaker[Session]) -> None:
    assert isinstance(build_queue(settings, session_factory), DBQueue)


def test_claim_next_is_exclusive(session_factory: sessionmaker[Session]) -> None:
    queue = _queue(session_factory)
    job_id = _enqueue(session_factory, queue)

    claimed = queue.claim_next("worker-a")
    assert claimed is not None and claimed.id == job_id
    assert claimed.status is JobStatus.RUNNING and claimed.attempts == 1 and claimed.worker_id == "worker-a"
    assert queue.claim_next("worker-b") is None
    assert queue.claim(job_id, "worker-b") is None


def test_heartbeat_updates_job_and_document_progress(session_factory: sessionmaker[Session]) -> None:
    queue = _queue(session_factory)
    job_id = _enqueue(session_factory, queue)
    queue.claim_next("w")
    queue.heartbeat(job_id, progress=0.5)
    job = _job(session_factory, job_id)
    assert job.progress == 0.5
    with session_factory() as session:
        assert session.get(Document, job.document_id).progress == 0.5  # type: ignore[union-attr]


def test_complete_marks_succeeded(session_factory: sessionmaker[Session]) -> None:
    queue = _queue(session_factory)
    job_id = _enqueue(session_factory, queue)
    queue.claim_next("w")
    queue.complete(job_id)
    job = _job(session_factory, job_id)
    assert job.status is JobStatus.SUCCEEDED and job.progress == 1.0 and job.finished_at is not None


def test_fail_retries_until_max_attempts(session_factory: sessionmaker[Session]) -> None:
    queue = _queue(session_factory, max_attempts=2)
    job_id = _enqueue(session_factory, queue)

    queue.claim_next("w")
    assert queue.fail(job_id, "boom") is JobStatus.QUEUED
    assert queue.claim_next("w") is not None  # retry available immediately (base delay 0)
    assert queue.fail(job_id, "boom again") is JobStatus.FAILED

    job = _job(session_factory, job_id)
    assert job.attempts == 2 and job.last_error == "boom again"
    assert queue.claim_next("w") is None
    with session_factory() as session:
        types = [e.event_type for e in session.query(ProcessingEvent).order_by(ProcessingEvent.id)]
    assert types == ["job_queued", "job_started", "job_retry_scheduled", "job_started", "job_failed"]


def test_non_retryable_failure_is_final(session_factory: sessionmaker[Session]) -> None:
    queue = _queue(session_factory)
    job_id = _enqueue(session_factory, queue)
    queue.claim_next("w")
    assert queue.fail(job_id, "corrupted file", retryable=False) is JobStatus.FAILED


def test_retry_backoff_delays_next_claim(session_factory: sessionmaker[Session]) -> None:
    queue = _queue(session_factory, retry_base_seconds=60)
    job_id = _enqueue(session_factory, queue)
    queue.claim_next("w")
    queue.fail(job_id, "transient")
    assert queue.claim_next("w") is None
    assert _job(session_factory, job_id).available_at > utcnow() + timedelta(seconds=50)


def test_recover_stale_requeues_dead_worker_jobs(session_factory: sessionmaker[Session]) -> None:
    queue = _queue(session_factory, stale_seconds=60)
    job_id = _enqueue(session_factory, queue)
    queue.claim_next("dead-worker")
    assert queue.recover_stale() == []  # fresh heartbeat

    with session_factory() as session:
        session.execute(update(Job).where(Job.id == job_id).values(heartbeat_at=utcnow() - timedelta(minutes=10)))
        session.commit()

    assert queue.recover_stale() == [job_id]
    job = _job(session_factory, job_id)
    assert job.status is JobStatus.QUEUED and "stale" in (job.last_error or "")
