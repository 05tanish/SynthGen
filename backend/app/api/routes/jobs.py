from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session
from app.db.database import get_db
from app.models.job import Job, JobStatus
from app.models.user import User
from app.api.deps import get_current_user
from app.tools.acceptance_policy import determine_release_status
import os
import httpx

router = APIRouter()


def _public_evaluation_report(report):
    """Hide internal Evidently diagnostics from customer-facing API responses."""
    if not isinstance(report, dict):
        return report
    public_report = dict(report)
    public_report.pop("evidently_details", None)
    statuses = public_report.get("component_statuses")
    if isinstance(statuses, dict):
        public_report["component_statuses"] = {
            key: value for key, value in statuses.items() if key != "evidently_drift"
        }
    return public_report


def _evaluation_response_fields(job: Job) -> dict:
    report = job.evaluation_report_json
    generation_status = job.status.value.lower() if hasattr(job.status, 'value') else str(job.status).lower()
    if isinstance(report, dict):
        status = report.get("evaluation_status", "UNKNOWN")
        acceptance_status = report.get("acceptance_status")
        evaluation_mode = report.get("evaluation_mode")
        requested_evaluation_mode = report.get("requested_evaluation_mode") or evaluation_mode
        provenance = report.get("provenance")
        decision = report.get("acceptance_decision") if isinstance(report.get("acceptance_decision"), dict) else None
        policy_configured = (
            bool(decision.get("policy_configured")) if decision and "policy_configured" in decision else None
        )
    elif generation_status in {"pending", "running"}:
        status = "PENDING"
        acceptance_status = "UNDETERMINED"
        evaluation_mode = None
        requested_evaluation_mode = None
        provenance = None
        policy_configured = None
    elif generation_status == "completed":
        status = "INCOMPLETE"
        acceptance_status = "UNDETERMINED"
        evaluation_mode = None
        requested_evaluation_mode = None
        provenance = None
        policy_configured = None
    else:
        status = "UNKNOWN"
        acceptance_status = "UNDETERMINED"
        evaluation_mode = None
        requested_evaluation_mode = None
        provenance = None
        policy_configured = None
    # Historical reports contain a `passed` field but no lifecycle status. Do
    # not reinterpret those old records as proof the current evaluation ran.
    quality_accepted = None
    if status == "COMPLETED":
        quality_accepted = (report or {}).get("quality_accepted")
        if quality_accepted is None and "acceptance_status" not in (report or {}):
            quality_accepted = (report or {}).get("passed")
    if acceptance_status is None:
        if quality_accepted is True:
            acceptance_status = "ACCEPTED"
        elif quality_accepted is False:
            acceptance_status = "REJECTED"
        else:
            acceptance_status = "UNDETERMINED"

    artifact_available = bool(job.synthetic_file_path)
    release_status, eligible_for_release, release_reason = determine_release_status(
        generation_status=generation_status,
        evaluation_status=status,
        acceptance_status=acceptance_status,
        policy_configured=policy_configured,
        artifact_available=artifact_available,
    )
    return {
        "generation_status": generation_status,
        "artifact_available": artifact_available,
        "evaluation_status": status,
        "acceptance_status": acceptance_status,
        "evaluation_mode": evaluation_mode,
        "requested_evaluation_mode": requested_evaluation_mode,
        "quality_accepted": quality_accepted,
        "policy_configured": policy_configured,
        "release_status": release_status,
        "eligible_for_release": eligible_for_release,
        "release_reason": release_reason,
        "provenance": provenance,
    }

@router.get("/{job_id}")
def get_job_status(job_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.cache.cache_service import CacheService

    cached = CacheService.get_job_status(job_id)
    if cached and cached.get("_user_id") == current_user.id:
        return {k: v for k, v in cached.items() if k != "_user_id"}

    job = db.query(Job).filter(Job.id == job_id, Job.user_id == current_user.id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    progress = 0
    payload = {
        "id": job.id,
        "dataset_id": job.dataset_id,
        "status": job.status.value.lower() if hasattr(job.status, 'value') else str(job.status).lower(),
        "current_step": job.current_step,
        "progress_percent": progress,
        "error_message": job.error_message,
        "evaluation_report": _public_evaluation_report(job.evaluation_report_json),
        **_evaluation_response_fields(job),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }
    CacheService.set_job_status(job.id, {**payload, "_user_id": current_user.id})
    return payload

@router.get("/{job_id}/download")
async def download_synthetic_data(
    job_id: int,
    allow_unapproved: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    job = db.query(Job).filter(Job.id == job_id, Job.user_id == current_user.id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
        
    if job.status != JobStatus.COMPLETED or not job.synthetic_file_path:
        raise HTTPException(status_code=400, detail="Data is not ready or failed to generate")

    # Enforce backend release gate: if an acceptance policy was configured and
    # the artifact is NOT APPROVED_FOR_RELEASE, block automatic release unless
    # the caller explicitly passes allow_unapproved=true for inspection.
    gate = _evaluation_response_fields(job)
    release_status = gate["release_status"]
    eligible_for_release = gate["eligible_for_release"]
    policy_configured = gate["policy_configured"]
    acceptance_status = gate["acceptance_status"]
    if policy_configured is True and not eligible_for_release and not allow_unapproved:
        report = job.evaluation_report_json if isinstance(job.evaluation_report_json, dict) else {}
        reasons = ((report.get("acceptance_decision") or {}).get("reasons") or [gate["release_reason"]])
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Download blocked by release gate: artifact is not quality-approved.",
                "release_status": release_status,
                "acceptance_status": acceptance_status,
                "evaluation_status": gate["evaluation_status"],
                "eligible_for_release": False,
                "reasons": reasons,
                "inspection_hint": "Pass ?allow_unapproved=true to download this unapproved artifact for inspection only.",
            },
        )

    release_headers = {
        "X-SynthGen-Release-Status": release_status,
        "X-SynthGen-Quality-Approved": "true" if eligible_for_release else "false",
        "X-SynthGen-Acceptance-Status": str(acceptance_status),
        "X-SynthGen-Inspection-Download": "true" if (allow_unapproved and not eligible_for_release) else "false",
    }
    
    # Use a friendly download filename
    from app.models.dataset import Dataset
    dataset = db.query(Dataset).filter(Dataset.id == job.dataset_id).first()
    friendly_name = (dataset.name or "dataset").replace(" ", "_")[:40] if dataset else "dataset"
    from datetime import date
    download_name = f"{friendly_name}_{date.today().isoformat()}.csv"
    
    # Check if synthetic_file_path is a URL (Cloudinary) or local path
    if job.synthetic_file_path.startswith("http://") or job.synthetic_file_path.startswith("https://"):
        # It's a Cloudinary URL - fetch and stream it
        async with httpx.AsyncClient() as client:
            try:
                response = await client.get(job.synthetic_file_path, timeout=30.0)
                response.raise_for_status()
                
                # Stream the content
                async def stream_content():
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        yield chunk
                
                return StreamingResponse(
                    stream_content(),
                    media_type='text/csv',
                    headers={
                        'Content-Disposition': f'attachment; filename="{download_name}"',
                        **release_headers,
                    }
                )
            except httpx.HTTPError as e:
                raise HTTPException(status_code=500, detail="Failed to download file. Please try again later.")
    else:
        # It's a local file path (legacy support)
        if not os.path.exists(job.synthetic_file_path):
            raise HTTPException(status_code=404, detail="Generated file is not available. Please generate again.")
        
        return FileResponse(
            path=job.synthetic_file_path,
            filename=download_name,
            media_type='text/csv',
            headers=release_headers,
        )


@router.get("/by-dataset/{dataset_id}")
def get_job_by_dataset(dataset_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Get the latest job for a given dataset. Used by History and Dataset detail pages."""
    from sqlalchemy import desc
    from app.cache.cache_service import CacheService

    cached = CacheService.get_latest_job_for_dataset(dataset_id)
    if cached and cached.get("_user_id") == current_user.id:
        return {k: v for k, v in cached.items() if k != "_user_id"}

    job = (
        db.query(Job)
        .filter(Job.dataset_id == dataset_id, Job.user_id == current_user.id)
        .order_by(desc(Job.created_at))
        .first()
    )
    if not job:
        raise HTTPException(status_code=404, detail="Generation job not found for this dataset")
    payload = {
        "id": job.id,
        "dataset_id": job.dataset_id,
        "status": job.status.value.lower() if hasattr(job.status, 'value') else str(job.status).lower(),
        "current_step": job.current_step,
        "error_message": job.error_message,
        "evaluation_report": _public_evaluation_report(job.evaluation_report_json),
        **_evaluation_response_fields(job),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }
    CacheService.set_latest_job_for_dataset(dataset_id, {**payload, "_user_id": current_user.id})
    return payload


@router.post("/{job_id}/cancel")
def cancel_job(job_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    Cancel a running or pending generation job.
    The job status will be set to CANCELLED, and the worker will detect this and stop processing.
    """
    from app.core.logging import logger
    
    job = db.query(Job).filter(Job.id == job_id, Job.user_id == current_user.id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    
    # Can only cancel pending or running jobs
    if job.status not in [JobStatus.PENDING, JobStatus.RUNNING]:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot cancel job with status '{job.status}'. Only pending or running jobs can be cancelled."
        )
    
    # Update job status to cancelled
    job.status = JobStatus.CANCELLED
    job.current_step = "cancelled_by_user"
    job.error_message = "Cancelled by user"
    from datetime import datetime, timezone
    job.updated_at = datetime.now(timezone.utc)
    
    db.commit()
    db.refresh(job)

    from app.cache.cache_service import CacheService
    from app.cache.job_queue import mark_job_cancelled
    mark_job_cancelled(job.id)
    CacheService.invalidate_job_status(job.id, dataset_id=job.dataset_id)

    logger.info(f"Job {job_id} cancelled by user {current_user.id}")
    
    return {
        "status": "cancelled",
        "message": "Job cancellation requested. The job will stop processing.",
        "job_id": job.id
    }
