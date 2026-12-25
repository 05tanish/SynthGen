"""
graph_worker.py — generation & evaluation job executor

Runs in a daemon thread started by main.py (run_worker_thread).
All DB writes use fresh sessions to avoid Neon idle-connection drops.

Reliability guarantees:
- Exact evaluated artifact bytes are uploaded without post-evaluation mutation.
- Cancellation is checked before workflow execution and before final publication.
- Completion status, artifact path, and evaluation report commit atomically in
  one transaction (with explicit fallback reporting if JSON persistence fails).
- Pre-split temporary train/holdout files are always cleaned up.
"""
import os
import time
import uuid
import concurrent.futures
from datetime import datetime, timezone

from app.db.database import SessionLocal
from app.models.job import Job, JobStatus
from app.models.dataset import Dataset
from app.models.user import User  # noqa: F401 — needed for FK resolution
from app.graph.workflow import build_workflow
from app.graph.state import GraphState
from app.core.logging import logger
from app.core.config import settings
from app.core import storage as cloud_storage

# Hard cap on entire workflow execution (LLM + fit + evaluate)
WORKFLOW_TIMEOUT_SECONDS = 900  # 15 minutes


# ─────────────────────────────────────────────────────────────────────────────
# DB helpers — always open a fresh session, never reuse long-lived ones
# ─────────────────────────────────────────────────────────────────────────────

def _db_update_job_status(job_id: int, **kwargs) -> bool:
    """
    Write job fields using a brand-new DB session.
    Returns True on success, False on failure. Never raises.
    """
    db = SessionLocal()
    try:
        job = db.query(Job).filter(Job.id == job_id).first()
        if not job:
            logger.error(f"[DB] Job {job_id} not found when updating {list(kwargs.keys())}")
            return False
        for key, value in kwargs.items():
            if key == 'progress_percent':
                continue  # column not in schema yet
            setattr(job, key, value)
        job.updated_at = datetime.now(timezone.utc)
        db.commit()
        dataset_id = job.dataset_id
        logger.info(f"[DB] Job {job_id} updated: {list(kwargs.keys())}")
        try:
            from app.cache.cache_service import CacheService
            CacheService.invalidate_job_status(job_id, dataset_id=dataset_id)
        except Exception:
            pass
        return True
    except Exception as e:
        db.rollback()
        logger.error(f"[DB] Failed to update job {job_id} ({list(kwargs.keys())}): {e}", exc_info=True)
        return False
    finally:
        db.close()


def _is_job_cancelled(job_id: int) -> bool:
    """Check Redis cancel flag first to avoid unnecessary DB hits during runs."""
    from app.cache.job_queue import is_job_cancelled_cached

    cached = is_job_cancelled_cached(job_id)
    if cached is not None:
        return cached
    db = SessionLocal()
    try:
        job = db.query(Job).filter(Job.id == job_id).first()
        return bool(job and job.status == JobStatus.CANCELLED)
    except Exception as e:
        logger.warning(f"[DB] Cancellation check failed for job {job_id}: {e}")
        return False
    finally:
        db.close()


def _cleanup_temp_file(file_path: str):
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
        except Exception as e:
            logger.warning(f"[CLEANUP] Could not delete {file_path}: {e}")


def _select_generated_artifact(final_state: dict):
    """Select the best publishable artifact without treating it as quality acceptance."""
    quality_accepted = final_state.get("quality_accepted")
    if quality_accepted is None and "is_successful" in final_state:
        quality_accepted = bool(final_state.get("is_successful")) if final_state.get("evaluation_status") == "COMPLETED" else None

    artifact_path = final_state.get("best_synthetic_data_path") or final_state.get("synthetic_data_path")
    report = final_state.get("best_evaluation_report") or final_state.get("evaluation_report")

    if not artifact_path or not os.path.exists(artifact_path):
        alt_path = final_state.get("synthetic_data_path")
        if alt_path and os.path.exists(alt_path):
            artifact_path = alt_path
            report = final_state.get("evaluation_report")

    available = bool(artifact_path and os.path.exists(artifact_path))
    if available and not report:
        report = {
            "evaluation_status": "INCOMPLETE",
            "acceptance_status": "UNDETERMINED",
            "quality_accepted": None,
            "error_message": "A generated artifact is available, but no evaluation report was produced.",
            "limitations": ["Quality was not evaluated successfully; no quality acceptance decision was made."],
        }
    return artifact_path, report, available


def _reset_stale_running_jobs():
    """Reset jobs left RUNNING by a previous crash/deploy."""
    db = SessionLocal()
    try:
        stale = db.query(Job).filter(Job.status == JobStatus.RUNNING).all()
        if stale:
            ids = [j.id for j in stale]
            logger.warning(f"[STARTUP] Resetting {len(stale)} stale RUNNING jobs to FAILED: {ids}")
            for job in stale:
                job.status = JobStatus.FAILED
                job.current_step = "failed"
                job.error_message = "Interrupted by server restart — please retry."
                job.updated_at = datetime.now(timezone.utc)
            db.commit()
        else:
            logger.info("[STARTUP] No stale RUNNING jobs found.")

        pending = db.query(Job).filter(Job.status == JobStatus.PENDING).order_by(Job.created_at).all()
        if pending:
            from app.cache.job_queue import enqueue_job
            logger.info(f"[STARTUP] Re-enqueuing {len(pending)} orphaned PENDING jobs into Redis: {[j.id for j in pending]}")
            for job in pending:
                enqueue_job(job.id)
    except Exception as e:
        db.rollback()
        logger.error(f"[STARTUP] Failed to reset stale jobs: {e}", exc_info=True)
    finally:
        db.close()


# ─────────────────────────────────────────────────────────────────────────────
# Main job runner
# ─────────────────────────────────────────────────────────────────────────────

def run_generation_job(job_id: int):
    logger.info("=" * 72)
    logger.info(f"🚀 JOB {job_id} — STARTING")
    logger.info("=" * 72)

    local_source_path = None
    synth_tmp_path = None
    prepared_tmp_path = None
    prepared_train_tmp_path = None
    train_tmp_path = None
    validation_tmp_path = None
    holdout_tmp_path = None
    final_state = {}
    evaluation_run_id = str(uuid.uuid4())

    # ── 1. Load job + dataset, mark RUNNING (idempotent guard) ───────────────
    try:
        db = SessionLocal()
        try:
            job = db.query(Job).filter(Job.id == job_id).with_for_update().first()
            if not job:
                logger.error(f"[JOB {job_id}] Not found in DB.")
                return
            if job.status == JobStatus.RUNNING:
                logger.warning(f"[JOB {job_id}] Already RUNNING — skipping duplicate.")
                return
            if job.status == JobStatus.CANCELLED:
                logger.info(f"[JOB {job_id}] Cancelled before start.")
                return
            if job.status not in (JobStatus.PENDING,):
                logger.warning(f"[JOB {job_id}] Unexpected status {job.status} — skipping.")
                return

            dataset = db.query(Dataset).filter(Dataset.id == job.dataset_id).first()
            if not dataset:
                db.rollback()
                db.close()
                _db_update_job_status(job_id, status=JobStatus.FAILED,
                                      error_message="Dataset not found.")
                return

            ds_schema_json = dataset.schema_json if isinstance(dataset.schema_json, dict) else {}
            ds = {
                "id": dataset.id,
                "name": dataset.name,
                "row_count": dataset.row_count,
                "source_filename": dataset.source_filename,
                "source_type": dataset.source_type,
                "prompt": dataset.prompt,
                "profile_json": dataset.profile_json,
                "relationships_json": dataset.relationships_json or {},
                "schema_json": ds_schema_json,
                "created_at": dataset.created_at.isoformat() if dataset.created_at else None,
            }

            job.status = JobStatus.RUNNING
            job.current_step = "loading_data"
            job.updated_at = datetime.now(timezone.utc)
            db.commit()
            logger.info(f"[JOB {job_id}] Marked RUNNING — dataset '{ds['name']}' ({ds['row_count']} rows, run_id={evaluation_run_id})")
        finally:
            db.close()

    except Exception as e:
        logger.error(f"[JOB {job_id}] Failed during DB load: {e}", exc_info=True)
        _db_update_job_status(job_id, status=JobStatus.FAILED,
                              error_message=f"Startup error: {str(e)[:200]}")
        return

    # ── 2. Download source file ───────────────────────────────────────────────
    try:
        source_ref = ds["source_filename"]
        logger.info(f"[JOB {job_id}] Source ref: {source_ref[:80] if source_ref else 'None'}")

        if source_ref and source_ref.startswith("http"):
            t = time.time()
            ext = os.path.splitext(source_ref.split("?")[0])[-1] or ".csv"
            local_source_path = cloud_storage.download_to_temp(source_ref, suffix=ext)
            source_path = local_source_path
            logger.info(f"[JOB {job_id}] Downloaded source in {time.time()-t:.1f}s → {source_path}")
        elif source_ref:
            from app.tools.provenance import safe_resolve_local_source_path
            source_path = safe_resolve_local_source_path(source_ref)
            logger.info(f"[JOB {job_id}] Using verified local source: {source_path}")
        else:
            source_path = None

        if not source_path or not os.path.exists(source_path):
            logger.error(f"[JOB {job_id}] Source file missing: {source_path}")
            _db_update_job_status(job_id, status=JobStatus.FAILED,
                                  error_message="Source file not found.")
            return

    except Exception as e:
        logger.error(f"[JOB {job_id}] File download failed: {e}", exc_info=True)
        _db_update_job_status(job_id, status=JobStatus.FAILED,
                              error_message=f"Download error: {str(e)[:200]}")
        return

    if _is_job_cancelled(job_id):
        logger.info(f"[JOB {job_id}] Cancelled before workflow execution.")
        _cleanup_temp_file(local_source_path)
        return

    # ── 3. Run LangGraph workflow ─────────────────────────────────────────────
    try:
        _db_update_job_status(job_id, current_step="running_graph")

        eval_config = dict((ds.get("schema_json") or {}).get("evaluation_config") or {})
        provenance_meta = dict((ds.get("schema_json") or {}).get("provenance") or {})
        if not provenance_meta.get("upload_timestamp") and ds.get("created_at"):
            provenance_meta["upload_timestamp"] = ds["created_at"]
        if not provenance_meta.get("origin"):
            provenance_meta["origin"] = "prompt_seed" if ds.get("source_type") == "prompt" else "user_upload"
        if not provenance_meta.get("dataset_role"):
            provenance_meta["dataset_role"] = "reference"
        if not provenance_meta.get("provenance_declaration"):
            provenance_meta["provenance_declaration"] = "unknown_provenance"

        from app.tools.provenance import compute_file_sha256
        ref_sha256 = provenance_meta.get("reference_sha256") or compute_file_sha256(source_path)

        initial_state: GraphState = {
            "dataset_id": ds["id"],
            "reference_dataset_id": ds["id"],
            "synthetic_dataset_id": f"job-{job_id}-synthetic",
            "generation_job_id": job_id,
            "reference_sha256": ref_sha256,
            "requirement": ds["prompt"],
            "requirement_analysis": None,
            "real_data_path": source_path,
            "prepared_data_path": None,
            "train_data_path": None,
            "prepared_train_data_path": None,
            "validation_data_path": None,
            "holdout_data_path": None,
            "provenance_metadata": provenance_meta,
            "split_metadata": None,
            "holdout_isolated": False,
            "evaluation_mode": eval_config.get("evaluation_mode", "standard_reference"),
            "requested_evaluation_mode": eval_config.get("evaluation_mode", "standard_reference"),
            "strict_split_failed": False,
            "strict_split_error": None,
            "evaluation_run_id": evaluation_run_id,
            "intended_task": eval_config.get("intended_task", "synthetic_generation"),
            "preparation_config": eval_config.get("preparation_config"),
            "requested_generator": eval_config.get("requested_generator"),
            "intelligence_profile": None,
            "qualification_result": None,
            "generator_compatibility": None,
            "preparation_manifest": None,
            "prompt_schema_conflicts": [],
            "schema_json": ds["schema_json"],
            "profile_json": ds["profile_json"],
            "relationships_json": ds["relationships_json"],
            "evaluation_config": eval_config,
            "generator_metadata": None,
            "generation_plan": None,
            "attempted_plan_signatures": [],
            "synthetic_data_path": None,
            "artifact_sha256": None,
            "evaluation_report": None,
            "evaluation_summary": None,
            "evaluation_status": "PENDING",
            "acceptance_status": "UNDETERMINED",
            "quality_accepted": None,
            "release_status": "NOT_READY",
            "eligible_for_release": False,
            "evaluation_component": None,
            "iteration_history": [],
            "best_iteration": None,
            "best_synthetic_data_path": None,
            "best_evaluation_report": None,
            "best_evaluation_summary": None,
            "iteration": 0,
            "max_iterations": settings.MAX_ITERATIONS,
            "is_successful": False,
            "status_message": "Starting workflow",
        }

        logger.info(f"[JOB {job_id}] Building workflow (MAX_ITERATIONS={settings.MAX_ITERATIONS}, mode={initial_state['evaluation_mode']})...")
        workflow = build_workflow()

        logger.info(f"[JOB {job_id}] Invoking workflow (timeout={WORKFLOW_TIMEOUT_SECONDS}s)...")
        t_wf = time.time()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(workflow.invoke, initial_state)
            try:
                final_state = future.result(timeout=WORKFLOW_TIMEOUT_SECONDS)
            except concurrent.futures.TimeoutError:
                raise RuntimeError(
                    f"Workflow timed out after {WORKFLOW_TIMEOUT_SECONDS}s."
                )
        prepared_tmp_path = final_state.get("prepared_data_path")
        prepared_train_tmp_path = final_state.get("prepared_train_data_path")
        train_tmp_path = final_state.get("train_data_path")
        validation_tmp_path = final_state.get("validation_data_path")
        holdout_tmp_path = final_state.get("holdout_data_path")
        logger.info(
            f"[JOB {job_id}] Workflow done in {time.time()-t_wf:.1f}s. "
            f"evaluation_status={final_state.get('evaluation_status')} "
            f"acceptance_status={final_state.get('acceptance_status')} "
            f"release_status={final_state.get('release_status')} "
            f"best_iteration={final_state.get('best_iteration')}"
        )

    except Exception as e:
        logger.error(f"[JOB {job_id}] Workflow FAILED: {e}", exc_info=True)
        _cleanup_temp_file(local_source_path)
        _cleanup_temp_file(prepared_tmp_path)
        _cleanup_temp_file(prepared_train_tmp_path)
        _cleanup_temp_file(train_tmp_path)
        _cleanup_temp_file(validation_tmp_path)
        _cleanup_temp_file(holdout_tmp_path)
        _db_update_job_status(job_id, status=JobStatus.FAILED,
                              current_step="failed",
                              error_message=str(e)[:500])
        return

    if _is_job_cancelled(job_id):
        logger.info(f"[JOB {job_id}] Cancelled before publishing artifact.")
        _cleanup_temp_file(local_source_path)
        _cleanup_temp_file(prepared_tmp_path)
        _cleanup_temp_file(prepared_train_tmp_path)
        _cleanup_temp_file(train_tmp_path)
        _cleanup_temp_file(validation_tmp_path)
        _cleanup_temp_file(holdout_tmp_path)
        _cleanup_temp_file(final_state.get("synthetic_data_path"))
        _cleanup_temp_file(final_state.get("best_synthetic_data_path"))
        return

    # ── 4. Upload EXACT evaluated artifact (NO post-evaluation mutation!) ───
    try:
        previous_synth_path = final_state.get("synthetic_data_path")
        synth_tmp_path, report, artifact_available = _select_generated_artifact(final_state)
        quality_accepted = (report or {}).get("quality_accepted") if isinstance(report, dict) else None
        if previous_synth_path and previous_synth_path != synth_tmp_path:
            _cleanup_temp_file(previous_synth_path)

        logger.info(
            f"[JOB {job_id}] Final: artifact_available={artifact_available} "
            f"evaluation_status={(report or {}).get('evaluation_status')} "
            f"quality_accepted={quality_accepted} path={synth_tmp_path}"
        )

        if artifact_available:
            # Update step so the frontend's "Finalizing dataset" step becomes active
            _db_update_job_status(job_id, current_step="saving_results")

            filename = f"synthetic_{ds['id']}_{uuid.uuid4().hex[:8]}.csv"
            size_kb = os.path.getsize(synth_tmp_path) / 1024

            logger.info(f"[JOB {job_id}] [4d] Uploading EXACT evaluated artifact {filename} ({size_kb:.0f} KB)...")
            t = time.time()
            cloudinary_url = None
            try:
                with open(synth_tmp_path, "rb") as f:
                    csv_bytes = f.read()
                cloudinary_url = cloud_storage.upload_file(
                    csv_bytes,
                    f"synthetic/{filename.replace('.csv', '')}",
                    "synthetix",
                )
                logger.info(f"[JOB {job_id}] [4d] Uploaded in {time.time()-t:.1f}s → {cloudinary_url}")
            except Exception as upload_err:
                logger.error(f"[JOB {job_id}] [4d] Upload FAILED in {time.time()-t:.1f}s: {upload_err}", exc_info=True)
            finally:
                _cleanup_temp_file(synth_tmp_path)
                synth_tmp_path = None

            if cloudinary_url:
                logger.info(f"[JOB {job_id}] [4e] Atomically writing COMPLETED + evaluation report to DB...")
                ok = _db_update_job_status(
                    job_id,
                    status=JobStatus.COMPLETED,
                    current_step="finished",
                    synthetic_file_path=cloudinary_url,
                    evaluation_report_json=report,
                )
                if not ok:
                    logger.error(f"[JOB {job_id}] Atomic commit failed; retrying with explicit persistence-failure report.")
                    fallback_report = {
                        "evaluation_status": "FAILED",
                        "acceptance_status": "UNDETERMINED",
                        "quality_accepted": None,
                        "failed_component": "report_persistence",
                        "error_message": "Artifact uploaded, but persisting the full evaluation report failed.",
                        "limitations": ["Evaluation report could not be saved to the database."],
                    }
                    _db_update_job_status(
                        job_id,
                        status=JobStatus.COMPLETED,
                        current_step="finished",
                        synthetic_file_path=cloudinary_url,
                        evaluation_report_json=fallback_report,
                    )
                logger.info("=" * 72)
                logger.info(f"✅ JOB {job_id} COMPLETED")
                logger.info("=" * 72)
            else:
                logger.error(f"[JOB {job_id}] [4e] Artifact upload failed — marking FAILED")
                _db_update_job_status(
                    job_id,
                    status=JobStatus.FAILED,
                    current_step="failed",
                    error_message="File upload failed. Please retry.",
                    evaluation_report_json=report,
                )

        else:
            _cleanup_temp_file(synth_tmp_path)
            error_msg = final_state.get("status_message", "No synthetic data was produced.")
            if not report:
                report = {
                    "evaluation_mode": final_state.get("evaluation_mode"),
                    "requested_evaluation_mode": final_state.get("requested_evaluation_mode"),
                    "strict_split_failed": bool(final_state.get("strict_split_failed")),
                    "strict_split_error": final_state.get("strict_split_error"),
                    "evaluation_status": "FAILED",
                    "acceptance_status": "REJECTED" if (final_state.get("qualification_result") or {}).get("qualification_status") == "UNSUITABLE" else "UNDETERMINED",
                    "quality_accepted": False if (final_state.get("qualification_result") or {}).get("qualification_status") == "UNSUITABLE" else None,
                    "release_status": "NOT_READY",
                    "eligible_for_release": False,
                    "error_message": error_msg,
                    "dataset_intelligence": {
                        "profile_summary": (final_state.get("intelligence_profile") or {}).get("summary"),
                        "qualification": final_state.get("qualification_result"),
                        "generator_compatibility": final_state.get("generator_compatibility"),
                    },
                }
            logger.error(f"[JOB {job_id}] No data produced. Reason: {error_msg}")
            _db_update_job_status(
                job_id,
                status=JobStatus.FAILED,
                current_step="failed",
                error_message=error_msg,
                evaluation_report_json=report,
            )

    except Exception as e:
        logger.error(f"[JOB {job_id}] Result processing CRASHED: {e}", exc_info=True)
        _cleanup_temp_file(synth_tmp_path)
        _db_update_job_status(
            job_id,
            status=JobStatus.FAILED,
            current_step="failed",
            error_message=f"Internal error: {str(e)[:300]}",
        )
    finally:
        _cleanup_temp_file(local_source_path)
        _cleanup_temp_file(prepared_tmp_path)
        _cleanup_temp_file(prepared_train_tmp_path)
        _cleanup_temp_file(train_tmp_path)
        _cleanup_temp_file(validation_tmp_path)
        _cleanup_temp_file(holdout_tmp_path)
