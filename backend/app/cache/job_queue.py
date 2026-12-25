"""Redis-backed job notification queue that lets Neon PostgreSQL scale to zero.

Previously, `main.py` and `run_worker.py` queried `SELECT * FROM jobs WHERE
status = 'PENDING'` every 5 seconds 24/7 (~518,400 queries/month). That
prevented Neon serverless Postgres from ever suspending (5-min idle timeout),
burning through the 100 CU-hr monthly free quota even with zero active users.

Now:
- Enqueuing a job pushes `job_id` onto Redis list `synthgen:pending_jobs` AND
  triggers an in-process `threading.Event` for instant local wakeup.
- Workers wait on the wake event / Redis queue and NEVER query Neon while idle.
- Startup runs a single DB reconciliation to re-enqueue any orphaned PENDING jobs.
"""

from collections import deque
import threading
from typing import Optional

from app.cache.redis import get_redis_client, is_redis_configured
from app.core.logging import logger


PENDING_QUEUE_KEY = "synthgen:pending_jobs"
JOB_CANCEL_PREFIX = "synthgen:job_cancelled:"

_wake_event = threading.Event()
_local_lock = threading.Lock()
_local_queue: deque[int] = deque()


def _decode_job_id(raw) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def enqueue_job(job_id: int) -> bool:
    """Publish a PENDING job ID to Redis and wake the in-process worker thread.

    Returns True if pushed to Redis, False if only queued in-process.
    """
    job_id_int = int(job_id)
    pushed_redis = False

    if is_redis_configured():
        try:
            client = get_redis_client()
            client.rpush(PENDING_QUEUE_KEY, str(job_id_int))
            pushed_redis = True
            logger.info(f"[QUEUE] Enqueued job {job_id_int} to Redis queue")
        except Exception as exc:
            logger.warning(f"[QUEUE] Redis enqueue failed for job {job_id_int}: {exc}; falling back to in-process wake.")

    with _local_lock:
        if job_id_int not in _local_queue:
            _local_queue.append(job_id_int)
    _wake_event.set()
    return pushed_redis


def dequeue_job(timeout_seconds: float = 15.0) -> Optional[int]:
    """Return the next job ID from local wake queue or Redis, without touching Postgres.

    Blocks on the in-process wake event for up to `timeout_seconds` when empty,
    so idle workers consume essentially zero CPU and ZERO database compute.
    """
    # 1. Instant local dequeue (0 network round-trips for same-process API + worker)
    with _local_lock:
        if _local_queue:
            job_id = _local_queue.popleft()
            # Keep Redis list clean if the same ID is sitting at the head
            _drain_matching_redis_head(job_id)
            return job_id

    # 2. Check Redis queue (supports separate standalone `run_worker.py` process)
    if is_redis_configured():
        try:
            client = get_redis_client()
            raw = client.lpop(PENDING_QUEUE_KEY)
            job_id = _decode_job_id(raw)
            if job_id is not None:
                return job_id
        except Exception as exc:
            logger.warning(f"[QUEUE] Redis dequeue error (will sleep without polling DB): {exc}")

    # 3. Idle sleep — woken immediately by `enqueue_job()` in same process
    _wake_event.wait(timeout=max(1.0, float(timeout_seconds)))
    _wake_event.clear()

    # Re-check local queue right after waking
    with _local_lock:
        if _local_queue:
            job_id = _local_queue.popleft()
            _drain_matching_redis_head(job_id)
            return job_id
    return None


def _drain_matching_redis_head(job_id: int) -> None:
    """Best-effort pop from Redis when already claimed via local fast-path."""
    if not is_redis_configured():
        return
    try:
        client = get_redis_client()
        raw = client.lpop(PENDING_QUEUE_KEY)
        popped = _decode_job_id(raw)
        if popped is not None and popped != job_id:
            # Put back a different job ID so it is never lost
            client.rpush(PENDING_QUEUE_KEY, str(popped))
    except Exception:
        pass


def mark_job_cancelled(job_id: int, ttl_seconds: int = 3600) -> None:
    """Record a fast cancellation flag in Redis so workers don't poll Postgres."""
    if not is_redis_configured():
        return
    try:
        client = get_redis_client()
        client.setex(f"{JOB_CANCEL_PREFIX}{int(job_id)}", ttl_seconds, "1")
    except Exception as exc:
        logger.debug(f"[QUEUE] Failed to set Redis cancel flag for job {job_id}: {exc}")


def is_job_cancelled_cached(job_id: int) -> Optional[bool]:
    """Return True if cancelled flag is present in Redis, False if Redis OK and absent, None if Redis unavailable."""
    if not is_redis_configured():
        return None
    try:
        client = get_redis_client()
        val = client.get(f"{JOB_CANCEL_PREFIX}{int(job_id)}")
        return bool(val)
    except Exception:
        return None
