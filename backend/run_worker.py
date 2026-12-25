#!/usr/bin/env python3
"""
Standalone worker process for processing generation jobs via Redis queue.
Does NOT poll PostgreSQL while idle so serverless databases (Neon) can scale to zero.

Usage:
    python3 run_worker.py
"""

import time
import signal
from app.cache.job_queue import dequeue_job
from app.core.config import settings
from app.workers.graph_worker import run_generation_job, _reset_stale_running_jobs
from app.core.logging import logger

shutdown_requested = False


def signal_handler(sig, frame):
    global shutdown_requested
    logger.info("\n🛑 Shutdown signal received. Finishing current job and exiting...")
    shutdown_requested = True


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


def main():
    logger.info("=" * 80)
    logger.info("🚀 SYNTHGEN STANDALONE WORKER (REDIS EVENT QUEUE — ZERO IDLE DB POLLING)")
    logger.info("=" * 80)

    try:
        _reset_stale_running_jobs()
    except Exception as exc:
        logger.error(f"Startup job recovery failed: {exc}")

    redis_wait = max(5, int(settings.WORKER_REDIS_POLL_SECONDS))

    while not shutdown_requested:
        try:
            job_id = dequeue_job(timeout_seconds=redis_wait)
            if job_id is not None:
                logger.info(f"Processing job {job_id}...")
                run_generation_job(job_id)
        except KeyboardInterrupt:
            logger.info("\n🛑 Keyboard interrupt received")
            break
        except Exception as e:
            logger.error(f"Error in worker loop: {e}", exc_info=True)
            time.sleep(5)

    logger.info("=" * 80)
    logger.info("✓ Worker stopped gracefully")
    logger.info("=" * 80)


if __name__ == "__main__":
    main()
