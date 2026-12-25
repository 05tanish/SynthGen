from fastapi import APIRouter, Depends, Header, UploadFile, File, HTTPException, Form
from fastapi.concurrency import run_in_threadpool
from typing import Optional, List
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
from app.db.database import get_db
from app.models.dataset import Dataset
from app.models.job import Job, JobStatus
from app.schemas.dataset import DatasetResponse, DatasetCreate
from app.tools.data_loader import load_from_file
from app.tools.dataset_profiler import profile_dataset
from app.tools.relationship_analyzer import analyze_relationships
from app.core.config import settings
from app.core import storage as cloud_storage
import hmac
import os
import re
import uuid
import tempfile
from app.agents.seed_generator_agent import SeedGeneratorAgent
from app.api.deps import get_current_user
from app.models.user import User
from app.core.logging import logger

router = APIRouter()


def infer_intended_task(context: Optional[str]) -> str:
    """Infer only clear use cases that change which existing evaluators apply."""
    text = (context or "").lower()
    if re.search(r"\b(privacy|anonymi[sz]|de[- ]?identif)\b", text):
        return "privacy_evaluation"
    if re.search(r"\b(robustness|stress test|edge[- ]case test)\b", text):
        return "robustness_test"
    if re.search(r"\b(machine learning|\bml\b|predict(?:ion)?|train(?:ing)? a model|classification|regression|forecast(?:ing)?)\b", text):
        return "ml_benchmark"
    return "synthetic_generation"


from datetime import datetime, timezone
from app.tools.provenance import build_provenance_metadata, compute_bytes_sha256
from app.tools.benchmark_registry import (
    BenchmarkAcquisitionError,
    acquire_benchmark_dataset,
    list_benchmarks,
)
from app.schemas.evaluation import DatasetRole


def _has_valid_admin_token(x_admin_token: Optional[str]) -> bool:
    configured = settings.ADMIN_HEALTH_TOKEN
    if not configured or not x_admin_token:
        return False
    return hmac.compare_digest(x_admin_token, configured)


def _require_internal_admin(x_admin_token: Optional[str]) -> None:
    """Fail closed: internal benchmark endpoints require configured ADMIN_HEALTH_TOKEN."""
    if not _has_valid_admin_token(x_admin_token):
        raise HTTPException(status_code=403, detail="Internal access token required.")


def _sanitize_public_dataset_response(dataset: Dataset) -> DatasetResponse:
    """Strip internal benchmark configuration and provenance before returning to ordinary users."""
    resp = DatasetResponse.model_validate(dataset)
    if isinstance(resp.schema_json, dict):
        schema_copy = dict(resp.schema_json)
        if isinstance(schema_copy.get("evaluation_config"), dict):
            eval_cfg = dict(schema_copy["evaluation_config"])
            eval_cfg.pop("independent_benchmark", None)
            schema_copy["evaluation_config"] = eval_cfg
        if isinstance(schema_copy.get("provenance"), dict):
            prov = dict(schema_copy["provenance"])
            is_internal_bench = prov.get("origin") == "public_benchmark_registry"
            for key in list(prov.keys()):
                if key.startswith("benchmark_"):
                    prov.pop(key, None)
            if is_internal_bench:
                for key in ("license", "citation", "download_timestamp", "authenticity_status"):
                    prov.pop(key, None)
                prov["origin"] = "internal_evaluation"
                if prov.get("dataset_role") == "benchmark":
                    prov["dataset_role"] = "reference"
                if prov.get("provenance_declaration") == "public_benchmark_registry":
                    prov["provenance_declaration"] = "internal_evaluation"
            schema_copy["provenance"] = prov
        resp = resp.model_copy(update={"schema_json": schema_copy})
    return resp


def _build_intelligence_snapshot(
    df,
    *,
    intended_task: str = "synthetic_generation",
    target_column: Optional[str] = None,
    task_type: Optional[str] = None,
    provenance: Optional[dict] = None,
) -> dict:
    """Run intelligence profiling, generator compatibility, and qualification at ingest."""
    from app.tools.dataset_intelligence import profile_dataset_intelligence
    from app.tools.generator_compatibility import assess_generator_compatibility
    from app.tools.dataset_qualifier import qualify_dataset

    intelligence = profile_dataset_intelligence(df, target_column=target_column, task_type=task_type)
    compatibility = assess_generator_compatibility(intelligence)
    qualification = qualify_dataset(
        intelligence,
        intended_task=intended_task,
        target_column=target_column,
        task_type=task_type,
        provenance=provenance or {},
        generator_compatibility=compatibility,
    )
    return {
        "profile_summary": intelligence.get("summary"),
        "qualification": qualification,
        "generator_compatibility": compatibility,
        "leakage_warnings": intelligence.get("leakage_warnings") or [],
        "potential_identifiers": intelligence.get("potential_identifiers") or [],
        "high_cardinality_columns": intelligence.get("high_cardinality_columns") or [],
    }

@router.post("/upload", response_model=DatasetResponse)
async def upload_dataset(
    file: UploadFile = File(...),
    prompt: Optional[str] = Form(None, max_length=2000),
    dataset_name: Optional[str] = Form(None, max_length=255),
    description: Optional[str] = Form(None, max_length=1000),
    dataset_purpose: Optional[str] = Form(None, max_length=255),
    dataset_role: Optional[str] = Form(None),
    evaluation_permission: Optional[bool] = Form(True),
    evaluation_target: Optional[str] = Form(None, max_length=255),
    evaluation_task: Optional[str] = Form(None),
    evaluation_mode: Optional[str] = Form(None),
    acceptance_policy: Optional[str] = Form("automatic"),
    provenance_declaration: Optional[str] = Form(None, max_length=255),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if evaluation_task and evaluation_task not in {"classification", "regression"}:
        raise HTTPException(status_code=400, detail="evaluation_task must be classification or regression")
    if evaluation_mode and evaluation_mode not in {"standard_reference", "strict_validation"}:
        raise HTTPException(status_code=400, detail="evaluation_mode must be standard_reference or strict_validation")
    valid_roles = {r.value for r in DatasetRole}
    resolved_role = (dataset_role.strip().lower() if dataset_role else DatasetRole.REFERENCE.value)
    if resolved_role not in valid_roles:
        raise HTTPException(status_code=400, detail=f"dataset_role must be one of {sorted(valid_roles)}")
    if evaluation_permission is False:
        raise HTTPException(status_code=400, detail="Permission to use the dataset for evaluation must be granted.")
    # Validate prompt length if provided
    if prompt and len(prompt) > 2000:
        raise HTTPException(status_code=400, detail="Prompt exceeds 2,000 character limit")
    
    # Validate extension
    allowed_extensions = [".csv", ".xlsx", ".xls", ".json", ".parquet"]
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in allowed_extensions:
        raise HTTPException(status_code=400, detail=f"Unsupported file extension: {ext}")

    # Read file bytes into memory
    file_bytes = await file.read()

    # Check size before doing anything expensive
    if len(file_bytes) > settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File too large")

    # Write to a temp file so existing loaders (pandas/pyarrow) can read by path
    file_id = str(uuid.uuid4())
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name

        # Run heavy CPU-bound profiling in a thread pool to avoid blocking the event loop
        loaded_data = await run_in_threadpool(load_from_file, tmp_path)

        # Validate row count (must be between 8 and 30,000)
        if loaded_data.row_count < 8:
            raise HTTPException(
                status_code=400,
                detail=f"Dataset has only {loaded_data.row_count} rows. Minimum 8 rows required for reliable synthetic generation."
            )

        if loaded_data.row_count > 30000:
            raise HTTPException(
                status_code=400,
                detail=f"Dataset has {loaded_data.row_count} rows. Maximum 30,000 rows allowed."
            )

        # Validate column count (max 100 columns)
        if loaded_data.column_count > 100:
            raise HTTPException(
                status_code=400,
                detail=f"Dataset has {loaded_data.column_count} columns. Maximum 100 columns allowed."
            )

        profile = await run_in_threadpool(profile_dataset, loaded_data.dataframe)
        relationships = await run_in_threadpool(analyze_relationships, loaded_data.dataframe)

        # Truncate JSON data to fit within limits (agents will re-truncate as needed)
        from app.schemas.dataset import truncate_json_data
        profile = truncate_json_data(profile, 1000, "Profile")
        relationships = truncate_json_data(relationships, 1000, "Relationships")

        # Parse desired row count from prompt, or default to uploaded file's row count
        from app.tools.synthetic_generator import parse_row_count_from_prompt
        desired_row_count = parse_row_count_from_prompt(prompt) if prompt else None
        final_row_count = desired_row_count if desired_row_count else loaded_data.row_count
        if final_row_count > 30000:
            logger.warning(f"Requested row count {final_row_count} exceeds limit. Capping to 30,000.")
            final_row_count = 30000

        # Upload to Cloudinary — store the returned URL as source_filename
        try:
            cloudinary_url = await run_in_threadpool(
                cloud_storage.upload_file,
                file_bytes,
                f"uploads/{file_id}",
                "synthetix",
            )
        except ValueError as ve:
            # Cloudinary credentials not configured
            logger.error(f"Cloudinary configuration error: {ve}")
            raise HTTPException(
                status_code=500,
                detail="File storage service is temporarily unavailable. Please try again later."
            )
        except Exception as e:
            # Cloudinary upload failed (network, quota, auth, etc.)
            logger.error(f"Cloudinary upload failed: {e}", exc_info=True)
            raise HTTPException(
                status_code=500,
                detail="File upload failed. Please try again later."
            )

        display_name = (dataset_name.strip()[:255] if dataset_name and dataset_name.strip() else file.filename)
        reference_sha256 = compute_bytes_sha256(file_bytes)
        provenance_meta = build_provenance_metadata(
            frame=loaded_data.dataframe,
            dataset_role=resolved_role,
            origin="user_upload",
            provenance_declaration=(provenance_declaration.strip() if provenance_declaration else "unknown_provenance"),
            upload_timestamp=datetime.now(timezone.utc).isoformat(),
            reference_sha256=reference_sha256,
            evaluation_mode=evaluation_mode or "strict_validation",
            extra_fields={
                "dataset_name": display_name,
                "dataset_description": description.strip() if description and description.strip() else None,
                "dataset_purpose": dataset_purpose.strip() if dataset_purpose and dataset_purpose.strip() else None,
                "evaluation_permission_granted": bool(evaluation_permission),
                "authenticity_status": "user_declared_unverified",
            },
        )
        intended_task = infer_intended_task(f"{dataset_purpose or ''} {prompt or ''}")
        intelligence_snapshot = await run_in_threadpool(
            _build_intelligence_snapshot,
            loaded_data.dataframe,
            intended_task=intended_task,
            target_column=evaluation_target.strip() if evaluation_target else None,
            task_type=evaluation_task,
            provenance=provenance_meta,
        )
        db_dataset = Dataset(
            name=display_name,
            source_type="upload",
            source_filename=cloudinary_url,   # URL instead of local path
            row_count=final_row_count,
            column_count=loaded_data.column_count,
            prompt=prompt,
            schema_json={
                "evaluation_config": {
                    "target_column": evaluation_target.strip() if evaluation_target else None,
                    "task_type": evaluation_task,
                    "intended_task": intended_task,
                    "evaluation_mode": evaluation_mode or "strict_validation",
                    "acceptance_policy": acceptance_policy.strip() if acceptance_policy else "automatic",
                },
                "provenance": provenance_meta,
                "dataset_intelligence": intelligence_snapshot,
            },
            profile_json=profile,
            relationships_json=relationships,
            user_id=current_user.id,
        )
        db.add(db_dataset)
        db.commit()
        db.refresh(db_dataset)
        
        # Cache profile and relationships & invalidate user's dataset list cache
        from app.cache.cache_service import CacheService
        CacheService.set_dataset_profile(db_dataset.id, profile)
        CacheService.set_dataset_relationships(db_dataset.id, relationships)
        CacheService.invalidate_user_datasets(current_user.id)
        
        return db_dataset

    except HTTPException:
        raise
    except Exception as e:
        from app.core.error_sanitiser import raise_safe_http_error
        raise_safe_http_error(e, status_code=500, context="upload_dataset")
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)


class PromptGenerationRequest(BaseModel):
    prompt: str = Field(max_length=2000, description="User prompt (max 2,000 chars)")
    row_count: int = Field(default=1000, ge=1, le=30000, description="Number of synthetic output rows to generate (max 30,000)")
    seed_row_count: Optional[int] = Field(default=None, ge=1, le=5000, description="Optional LLM seed size (defaults to server config PROMPT_SEED_DEFAULT_ROWS=1000)")
    format: str = "CSV"    # Output format (future use)
    evaluation_target: Optional[str] = Field(default=None, max_length=255)
    evaluation_task: Optional[str] = None
    evaluation_mode: Optional[str] = None
    acceptance_policy: Optional[str] = "automatic"
    provenance_declaration: Optional[str] = Field(default=None, max_length=255)
    benchmark_evaluation_enabled: bool = False
    benchmark_id: Optional[str] = Field(default=None, max_length=64)
    benchmark_target_column: Optional[str] = Field(default=None, max_length=255)
    benchmark_feature_mapping: Optional[dict] = None

    @field_validator("evaluation_task")
    @classmethod
    def validate_evaluation_task(cls, value):
        if value is not None and value not in {"classification", "regression"}:
            raise ValueError("evaluation_task must be classification or regression")
        return value

    @field_validator("evaluation_mode")
    @classmethod
    def validate_evaluation_mode(cls, value):
        if value is not None and value not in {"prompt_seed", "standard_reference", "strict_validation"}:
            raise ValueError("evaluation_mode must be prompt_seed, standard_reference, or strict_validation")
        return value

    @field_validator("evaluation_target")
    @classmethod
    def normalize_evaluation_target(cls, value):
        normalized = value.strip() if value else None
        return normalized or None


@router.post("/generate-from-prompt")
async def generate_from_prompt(
    request: PromptGenerationRequest,
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        logger.info(f"Generate-from-prompt called with prompt: {request.prompt[:100]}... | row_count: {request.row_count}")
        
        # Validate request (Pydantic will auto-validate, but we add extra checks)
        if request.row_count > 30000:
            raise HTTPException(
                status_code=400,
                detail="Row count exceeds maximum limit of 30,000 rows"
            )
        
        # Independent benchmark selection/configuration is internal-only.
        # Ordinary callers cannot specify or probe benchmark IDs/mappings.
        independent_benchmark_cfg = None
        if request.benchmark_evaluation_enabled or request.benchmark_id:
            if not _has_valid_admin_token(x_admin_token):
                raise HTTPException(
                    status_code=403,
                    detail="Benchmark selection is restricted to internal evaluation.",
                )
        if request.benchmark_evaluation_enabled:
            if not request.benchmark_id:
                raise HTTPException(
                    status_code=400,
                    detail="benchmark_id is required when benchmark_evaluation_enabled is true.",
                )
            from app.tools.benchmark_registry import get_benchmark_spec
            try:
                b_spec = get_benchmark_spec(request.benchmark_id)
            except BenchmarkAcquisitionError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            if request.benchmark_feature_mapping is not None:
                if not isinstance(request.benchmark_feature_mapping, dict) or not all(
                    isinstance(k, str) and isinstance(v, str)
                    for k, v in request.benchmark_feature_mapping.items()
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="benchmark_feature_mapping must be an object mapping benchmark_column -> synthetic_column strings.",
                    )
            independent_benchmark_cfg = {
                "enabled": True,
                "benchmark_id": b_spec.benchmark_id,
                "benchmark_target_column": request.benchmark_target_column or b_spec.target_column,
                "benchmark_feature_mapping": dict(request.benchmark_feature_mapping or {}),
                "benchmark_source": b_spec.source,
                "benchmark_license": b_spec.license,
            }

        # 1. Ask LLM to generate a structured seed dataset
        logger.info("Initializing SeedGeneratorAgent...")
        try:
            agent = SeedGeneratorAgent()
        except Exception as e:
            logger.error(f"Failed to initialize SeedGeneratorAgent: {e}")
            raise HTTPException(
                status_code=500,
                detail="AI service is temporarily unavailable. Please try again in a moment."
            )
        
        logger.info("Generating structured seed dataset from prompt...")
        try:
            seed_csv_str, seed_meta = await run_in_threadpool(
                agent.generate_seed_dataset,
                request.prompt,
                target_rows=request.seed_row_count,
            )
            logger.info(
                f"Seed dataset generated: {seed_meta['actual_seed_rows']}/{seed_meta['requested_seed_rows']} rows "
                f"(spec={seed_meta['spec_source']}, target={seed_meta['detected_target_column']})"
            )
        except ValueError as ve:
            # ValueError from seed generator carries a safe user-facing message
            logger.error(f"Seed generation ValueError: {ve}")
            raise HTTPException(status_code=400, detail=str(ve))
        except Exception as e:
            logger.error(f"Seed generation failed: {e}", exc_info=True)
            raise HTTPException(
                status_code=500,
                detail="Failed to generate seed data. The AI service may be rate-limited or unavailable. Please try again in a moment."
            )
        
        # 2. Write seed CSV to a temp file then upload to Cloudinary
        file_id = str(uuid.uuid4())
        seed_bytes = seed_csv_str.encode("utf-8")
        file_path = None
        
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".csv") as tmp:
                tmp.write(seed_bytes)
                file_path = tmp.name

            logger.info(f"Uploading seed CSV to Cloudinary...")
            try:
                cloudinary_url = await run_in_threadpool(
                    cloud_storage.upload_file,
                    seed_bytes,
                    f"uploads/{file_id}",
                    "synthetix",
                )
                logger.info(f"Cloudinary upload successful: {cloudinary_url}")
            except ValueError as ve:
                # Cloudinary credentials not configured
                logger.error(f"Cloudinary configuration error: {ve}")
                raise HTTPException(
                    status_code=500,
                    detail="File storage service is not configured. Please contact support or check CLOUDINARY credentials in environment variables."
                )
            except Exception as e:
                # Cloudinary upload failed (network, quota, auth, etc.)
                logger.error(f"Cloudinary upload failed: {e}", exc_info=True)
                raise HTTPException(
                    status_code=500,
                    detail="File upload failed. The storage service may be unavailable or over quota. Please try again later."
                )
                
            # 3. Process it just like a normal upload
            logger.info("Loading and profiling seed data...")
            loaded_data = await run_in_threadpool(load_from_file, file_path)
            
            # Validate seed dataset has minimum viable rows
            if loaded_data.row_count < 8:
                raise HTTPException(
                    status_code=400, 
                    detail=f"The AI generated only {loaded_data.row_count} seed rows. Minimum 8 rows required. This often happens with overly complex or safety-sensitive prompts. Please simplify your prompt and try again."
                )
            
            # Validate column count
            if loaded_data.column_count > 100:
                raise HTTPException(
                    status_code=400,
                    detail=f"Generated dataset has {loaded_data.column_count} columns. Maximum 100 columns allowed. Please simplify your prompt."
                )
            
            logger.info(f"Seed data loaded: {loaded_data.row_count} rows, {loaded_data.column_count} columns")
                
            profile = await run_in_threadpool(profile_dataset, loaded_data.dataframe)
            relationships = await run_in_threadpool(analyze_relationships, loaded_data.dataframe)
            
            # Truncate JSON data to fit within limits
            from app.schemas.dataset import truncate_json_data
            profile = truncate_json_data(profile, 1000, "Profile")
            relationships = truncate_json_data(relationships, 1000, "Relationships")
            
            # 4. Save to DB — embed row_count in prompt so graph_worker can parse it
            # We prefix the prompt with the row count instruction for reliable parsing
            enriched_prompt = f"Generate exactly {request.row_count} rows. {request.prompt}"
            
            # Ensure enriched prompt doesn't exceed limit
            if len(enriched_prompt) > 2000:
                enriched_prompt = enriched_prompt[:2000]
            
            logger.info("Creating dataset record in database...")
            # Prompt-generated seeds ALWAYS use strict pre-splitting regardless of requested mode.
            requested_eval_mode = request.evaluation_mode or "prompt_seed"
            resolved_prompt_mode = "prompt_seed"
            resolved_target = request.evaluation_target or seed_meta.get("detected_target_column")
            resolved_task = request.evaluation_task or (
                seed_meta.get("detected_task_type") if not request.evaluation_target else None
            )
            intended_task = infer_intended_task(request.prompt)
            provenance_meta = build_provenance_metadata(
                frame=loaded_data.dataframe,
                dataset_role="reference",
                origin="prompt_seed",
                provenance_declaration=request.provenance_declaration or "llm_generated_seed",
                upload_timestamp=datetime.now(timezone.utc).isoformat(),
                reference_sha256=compute_bytes_sha256(seed_bytes),
                evaluation_mode=resolved_prompt_mode,
                extra_fields={
                    "dataset_purpose": "prompt_only_generation",
                    "authenticity_status": "llm_generated_reference",
                    "reference_source": "llm_generated_seed",
                    "evaluation_protocol": "strict_pre_split",
                    "requested_seed_rows": seed_meta["requested_seed_rows"],
                    "actual_seed_rows": loaded_data.row_count,
                    "requested_synthetic_rows": request.row_count,
                    "seed_spec_source": seed_meta["spec_source"],
                    "seed_generation_method": seed_meta["generation_method"],
                },
            )
            intelligence_snapshot = await run_in_threadpool(
                _build_intelligence_snapshot,
                loaded_data.dataframe,
                intended_task=intended_task,
                target_column=resolved_target,
                task_type=resolved_task,
                provenance=provenance_meta,
            )
            db_dataset = Dataset(
                name=f"Generated: {request.prompt[:40]}...",
                source_type="prompt",
                source_filename=cloudinary_url,   # URL instead of local path
                row_count=request.row_count,
                column_count=loaded_data.column_count,
                prompt=enriched_prompt,
                schema_json={
                    "evaluation_config": {
                        "target_column": resolved_target,
                        "task_type": resolved_task,
                        "intended_task": intended_task,
                        "target_source": "user_configured" if request.evaluation_target else ("llm_spec" if resolved_target else None),
                        "evaluation_mode": resolved_prompt_mode,
                        "requested_evaluation_mode": requested_eval_mode,
                        "evaluation_protocol": "strict_pre_split",
                        "acceptance_policy": request.acceptance_policy or "automatic",
                        "match_training_size": True,
                        "independent_benchmark": independent_benchmark_cfg,
                    },
                    "provenance": provenance_meta,
                    "seed_metadata": seed_meta,
                    "dataset_intelligence": intelligence_snapshot,
                },
                profile_json=profile,
                relationships_json=relationships,
                user_id=current_user.id,
            )
            db.add(db_dataset)
            db.commit()
            db.refresh(db_dataset)
            
            # 5. Automatically enqueue the Generation Job to expand the seed dataset
            logger.info("Creating generation job...")
            job = Job(
                dataset_id=db_dataset.id,
                status=JobStatus.PENDING,
                current_step="queued",
                user_id=current_user.id
            )
            db.add(job)
            db.commit()
            db.refresh(job)

            from app.cache.cache_service import CacheService
            from app.cache.job_queue import enqueue_job
            CacheService.invalidate_user_datasets(current_user.id)
            CacheService.invalidate_job_status(job.id, dataset_id=db_dataset.id)
            enqueue_job(job.id)
            logger.info(f"Generation job {job.id} pushed to Redis queue — worker woken immediately")
            
            logger.info(f"Generation job started successfully. Job ID: {job.id}, Dataset ID: {db_dataset.id}")
            return {"message": "Generation job started", "job_id": job.id, "dataset_id": db_dataset.id}
        
        finally:
            # Clean up temp file
            if file_path and os.path.exists(file_path):
                try:
                    os.remove(file_path)
                except Exception as e:
                    logger.warning(f"Failed to clean up temp file {file_path}: {e}")

        
    except HTTPException:
        # Re-raise HTTP exceptions as-is
        raise
    except ValueError as e:
        # ValueError from seed generator carries a safe user-facing message
        logger.error(f"Seed generation ValueError: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        # Log full error for debugging
        logger.error(f"Unexpected error in generate_from_prompt: {e}", exc_info=True)
        from app.core.error_sanitiser import raise_safe_http_error
        raise_safe_http_error(e, status_code=500, context="generate_from_prompt")


class BenchmarkImportRequest(BaseModel):
    evaluation_mode: Optional[str] = "strict_validation"
    acceptance_policy: Optional[str] = "automatic"
    validation_size: float = Field(default=0.1, ge=0.0, lt=0.4)
    test_size: float = Field(default=0.2, gt=0.05, lt=0.5)
    prompt: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("evaluation_mode")
    @classmethod
    def validate_mode(cls, value):
        if value is not None and value not in {"standard_reference", "strict_validation"}:
            raise ValueError("evaluation_mode must be standard_reference or strict_validation")
        return value


class GenerateDatasetRequest(BaseModel):
    prompt: Optional[str] = Field(default=None, max_length=2000)
    evaluation_target: Optional[str] = Field(default=None, max_length=255)
    evaluation_task: Optional[str] = None
    evaluation_mode: Optional[str] = None
    acceptance_policy: Optional[str] = "automatic"
    intended_task: Optional[str] = None
    requested_generator: Optional[str] = None
    preparation_config: Optional[dict] = None

    @field_validator("evaluation_task")
    @classmethod
    def validate_task(cls, value):
        if value is not None and value not in {"classification", "regression"}:
            raise ValueError("evaluation_task must be classification or regression")
        return value

    @field_validator("evaluation_mode")
    @classmethod
    def validate_gen_mode(cls, value):
        if value is not None and value not in {"standard_reference", "strict_validation"}:
            raise ValueError("evaluation_mode must be standard_reference or strict_validation")
        return value

    @field_validator("intended_task")
    @classmethod
    def validate_intended_task(cls, value):
        valid = {"synthetic_generation", "ml_benchmark", "robustness_test", "privacy_evaluation"}
        if value is not None and value not in valid:
            raise ValueError(f"intended_task must be one of {sorted(valid)}")
        return value


@router.get("/benchmarks")
def get_benchmark_catalog(
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    """Internal-only catalog of registered public benchmark datasets."""
    _require_internal_admin(x_admin_token)
    return {"benchmarks": list_benchmarks()}


@router.post("/benchmarks/{benchmark_id}/import", response_model=DatasetResponse)
async def import_benchmark_dataset(
    benchmark_id: str,
    request: Optional[BenchmarkImportRequest] = None,
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Internal-only: acquire, checksum-verify, cache, and register a benchmark dataset."""
    _require_internal_admin(x_admin_token)
    req = request or BenchmarkImportRequest()
    try:
        df, csv_bytes, bench_meta = await run_in_threadpool(
            acquire_benchmark_dataset, benchmark_id
        )
    except BenchmarkAcquisitionError as exc:
        raise HTTPException(status_code=502 if "download" in str(exc).lower() or "upstream" in str(exc).lower() else 400, detail=str(exc))

    profile = await run_in_threadpool(profile_dataset, df)
    relationships = await run_in_threadpool(analyze_relationships, df)
    from app.schemas.dataset import truncate_json_data
    profile = truncate_json_data(profile, 1000, "Profile")
    relationships = truncate_json_data(relationships, 1000, "Relationships")

    file_id = str(uuid.uuid4())
    try:
        storage_ref = await run_in_threadpool(
            cloud_storage.upload_file,
            csv_bytes,
            f"benchmarks/{benchmark_id}/{file_id}",
            "synthetix",
        )
    except Exception as exc:
        logger.warning(f"Cloudinary unavailable for benchmark import; using verified local cache fallback: {exc}")
        from app.tools.benchmark_registry import get_benchmark_spec, _safe_cache_paths
        data_path, _ = _safe_cache_paths(get_benchmark_spec(benchmark_id))
        storage_ref = str(data_path)

    provenance_meta = build_provenance_metadata(
        frame=df,
        dataset_role="benchmark",
        origin="public_benchmark_registry",
        provenance_declaration="public_benchmark_registry",
        upload_timestamp=bench_meta["download_timestamp"],
        reference_sha256=bench_meta["file_sha256"],
        evaluation_mode=req.evaluation_mode or "strict_validation",
        extra_fields={
            "dataset_name": bench_meta["dataset_name"],
            "dataset_description": bench_meta["description"],
            "dataset_purpose": "benchmark_evaluation",
            "evaluation_permission_granted": True,
            "authenticity_status": "registered_public_benchmark",
            "benchmark_id": bench_meta["benchmark_id"],
            "benchmark_source": bench_meta["benchmark_source"],
            "benchmark_url": bench_meta["benchmark_url"],
            "license": bench_meta["license"],
            "citation": bench_meta["citation"],
            "benchmark_version": bench_meta["benchmark_version"],
            "download_timestamp": bench_meta["download_timestamp"],
        },
    )
    intelligence_snapshot = await run_in_threadpool(
        _build_intelligence_snapshot,
        df,
        intended_task="ml_benchmark" if bench_meta.get("target_column") else "synthetic_generation",
        target_column=bench_meta.get("target_column"),
        task_type=bench_meta.get("task_type"),
        provenance=provenance_meta,
    )
    db_dataset = Dataset(
        name=bench_meta["dataset_name"],
        source_type="benchmark",
        source_filename=storage_ref,
        row_count=len(df),
        column_count=len(df.columns),
        prompt=req.prompt,
        schema_json={
            "evaluation_config": {
                "target_column": bench_meta["target_column"],
                "task_type": bench_meta["task_type"],
                "evaluation_mode": req.evaluation_mode or "strict_validation",
                "acceptance_policy": req.acceptance_policy or "automatic",
                "validation_size": req.validation_size,
                "test_size": req.test_size,
            },
            "provenance": provenance_meta,
            "dataset_intelligence": intelligence_snapshot,
        },
        profile_json=profile,
        relationships_json=relationships,
        user_id=current_user.id,
    )
    db.add(db_dataset)
    db.commit()
    db.refresh(db_dataset)

    from app.cache.cache_service import CacheService
    CacheService.set_dataset_profile(db_dataset.id, profile)
    CacheService.set_dataset_relationships(db_dataset.id, relationships)
    CacheService.invalidate_user_datasets(current_user.id)
    return db_dataset


@router.get("/", response_model=List[DatasetResponse])
async def get_datasets(skip: int = 0, limit: int = 100, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    Get all datasets for the authenticated user (Redis-cached for 60s).
    Supports pagination with skip and limit parameters.
    """
    try:
        from app.cache.cache_service import CacheService
        cached_list = CacheService.get_datasets_list(current_user.id, skip, limit)
        if cached_list is not None:
            return cached_list

        logger.info(f"Fetching datasets for user {current_user.id}")
        from sqlalchemy import func
        latest_job_sq = (
            db.query(Job.dataset_id, func.max(Job.created_at).label("latest_job_at"))
            .filter(Job.user_id == current_user.id)
            .group_by(Job.dataset_id)
            .subquery()
        )
        datasets = (
            db.query(Dataset)
            .outerjoin(latest_job_sq, Dataset.id == latest_job_sq.dataset_id)
            .filter(Dataset.user_id == current_user.id)
            .order_by(
                func.coalesce(latest_job_sq.c.latest_job_at, Dataset.created_at).desc(),
                Dataset.id.desc(),
            )
            .offset(skip)
            .limit(limit)
            .all()
        )
        logger.info(f"Found {len(datasets)} datasets for user {current_user.id}")
        
        result = []
        for dataset in datasets:
            try:
                result.append(_sanitize_public_dataset_response(dataset))
            except Exception as e:
                logger.error(f"Failed to serialize dataset {dataset.id}: {e}")
                continue
        
        CacheService.set_datasets_list(
            current_user.id, skip, limit,
            [item.model_dump(mode="json") for item in result],
            ttl_seconds=60,
        )
        return result
    except Exception as e:
        logger.error(f"Error fetching datasets for user {current_user.id}: {e}", exc_info=True)
        # Return empty list instead of raising error if it's just a query issue
        if "no such table" in str(e).lower() or "database" in str(e).lower():
            logger.warning("Database table not found or not initialized. Returning empty list.")
            return []
        from app.core.error_sanitiser import raise_safe_http_error
        raise_safe_http_error(e, status_code=500, context="get_datasets")


@router.get("/{dataset_id}", response_model=DatasetResponse)
def get_dataset(dataset_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.user_id == current_user.id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return _sanitize_public_dataset_response(dataset)


class PrepareDatasetRequest(BaseModel):
    dry_run: bool = False
    rename_duplicate_columns: bool = True
    normalize_whitespace_case: bool = False
    parse_datetime_strings: bool = False
    convert_numeric_strings: bool = False
    invalid_numeric_strategy: str = "keep"
    missing_strategy: str = "keep"
    duplicate_strategy: str = "keep"
    exclude_columns: List[str] = Field(default_factory=list)
    cap_outliers_iqr: bool = False
    name_suffix: str = Field(default=" (prepared)", max_length=64)


def _load_dataset_frame(dataset: Dataset):
    """Load an isolated read-only copy of a dataset's reference file."""
    source_ref = dataset.source_filename
    if not source_ref:
        raise HTTPException(status_code=422, detail="Dataset source file is missing.")
    if source_ref.startswith("http"):
        ext = os.path.splitext(source_ref.split("?")[0])[-1] or ".csv"
        tmp_path = cloud_storage.download_to_temp(source_ref, suffix=ext)
        try:
            return load_from_file(tmp_path).dataframe
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
    from app.tools.provenance import safe_resolve_local_source_path, ProvenanceValidationError
    try:
        safe_path = safe_resolve_local_source_path(source_ref)
    except ProvenanceValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not os.path.exists(safe_path):
        raise HTTPException(status_code=404, detail="Dataset file not found in storage.")
    return load_from_file(safe_path).dataframe


@router.get("/{dataset_id}/intelligence")
def get_dataset_intelligence(
    dataset_id: int,
    intended_task: str = "synthetic_generation",
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Profile, qualify, and assess generator compatibility without modifying the original dataset."""
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.user_id == current_user.id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")

    schema_data = dataset.schema_json if isinstance(dataset.schema_json, dict) else {}
    eval_cfg = schema_data.get("evaluation_config") or {}
    prov = schema_data.get("provenance") or {}
    df = _load_dataset_frame(dataset)

    from app.tools.dataset_intelligence import profile_dataset_intelligence
    from app.tools.generator_compatibility import assess_generator_compatibility
    from app.tools.dataset_qualifier import qualify_dataset

    intelligence = profile_dataset_intelligence(
        df,
        target_column=eval_cfg.get("target_column"),
        task_type=eval_cfg.get("task_type"),
    )
    compatibility = assess_generator_compatibility(intelligence)
    qualification = qualify_dataset(
        intelligence,
        intended_task=intended_task,
        target_column=eval_cfg.get("target_column"),
        task_type=eval_cfg.get("task_type"),
        provenance=prov,
        generator_compatibility=compatibility,
    )
    return {
        "dataset_id": dataset.id,
        "dataset_name": dataset.name,
        "provenance": _sanitize_public_dataset_response(dataset).schema_json.get("provenance", {}) if isinstance(dataset.schema_json, dict) else {},
        "profile": intelligence,
        "qualification": qualification,
        "generator_compatibility": compatibility,
    }


@router.get("/{dataset_id}/compatibility")
def get_dataset_compatibility(
    dataset_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return generator compatibility matrix for a dataset."""
    result = get_dataset_intelligence(dataset_id=dataset_id, db=db, current_user=current_user)
    return {
        "dataset_id": result["dataset_id"],
        "qualification_status": result["qualification"]["qualification_status"],
        "generators": result["generator_compatibility"],
    }


@router.post("/{dataset_id}/prepare")
async def prepare_dataset_version(
    dataset_id: int,
    request: PrepareDatasetRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a separate prepared dataset version without ever overwriting the original.

    Set `dry_run=true` to review the transformation manifest before persisting.
    """
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.user_id == current_user.id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")

    from app.tools.data_preparation import PreparationConfig, fit_and_apply_preparation

    df = await run_in_threadpool(_load_dataset_frame, dataset)
    cfg = PreparationConfig(
        rename_duplicate_columns=request.rename_duplicate_columns,
        normalize_whitespace_case=request.normalize_whitespace_case,
        parse_datetime_strings=request.parse_datetime_strings,
        convert_numeric_strings=request.convert_numeric_strings,
        invalid_numeric_strategy=request.invalid_numeric_strategy,
        missing_strategy=request.missing_strategy,
        duplicate_strategy=request.duplicate_strategy,
        exclude_columns=request.exclude_columns,
        cap_outliers_iqr=request.cap_outliers_iqr,
    )
    prepared_df, manifest, _stats = await run_in_threadpool(fit_and_apply_preparation, df, cfg)

    if request.dry_run:
        return {
            "dry_run": True,
            "original_dataset_id": dataset.id,
            "manifest": manifest,
        }

    csv_bytes = prepared_df.to_csv(index=False).encode("utf-8")
    file_id = str(uuid.uuid4())
    try:
        storage_ref = await run_in_threadpool(
            cloud_storage.upload_file, csv_bytes, f"prepared/{dataset.id}/{file_id}", "synthetix"
        )
    except Exception as exc:
        logger.error(f"Failed to upload prepared dataset: {exc}")
        raise HTTPException(status_code=500, detail="File storage service is temporarily unavailable.")

    orig_schema = dict(dataset.schema_json or {}) if isinstance(dataset.schema_json, dict) else {}
    orig_prov = dict(orig_schema.get("provenance") or {})
    new_name = (f"{dataset.name}{request.name_suffix}")[:255]
    prepared_prov = build_provenance_metadata(
        frame=prepared_df,
        dataset_role=orig_prov.get("dataset_role", "reference"),
        origin=orig_prov.get("origin", "user_upload"),
        provenance_declaration=orig_prov.get("provenance_declaration", "unknown_provenance"),
        upload_timestamp=datetime.now(timezone.utc).isoformat(),
        reference_sha256=compute_bytes_sha256(csv_bytes),
        extra_fields={
            "dataset_name": new_name,
            "dataset_purpose": "prepared_version",
            "authenticity_status": orig_prov.get("authenticity_status", "user_declared_unverified"),
            "parent_dataset_id": dataset.id,
            "preparation_manifest": manifest,
        },
    )
    profile = await run_in_threadpool(profile_dataset, prepared_df)
    relationships = await run_in_threadpool(analyze_relationships, prepared_df)
    from app.schemas.dataset import truncate_json_data
    profile = truncate_json_data(profile, 1000, "Profile")
    relationships = truncate_json_data(relationships, 1000, "Relationships")

    new_ds = Dataset(
        name=new_name,
        source_type="prepared",
        source_filename=storage_ref,
        row_count=len(prepared_df),
        column_count=len(prepared_df.columns),
        prompt=dataset.prompt,
        schema_json={
            "evaluation_config": dict(orig_schema.get("evaluation_config") or {}),
            "provenance": prepared_prov,
            "preparation_manifest": manifest,
        },
        profile_json=profile,
        relationships_json=relationships,
        user_id=current_user.id,
    )
    db.add(new_ds)
    db.commit()
    db.refresh(new_ds)
    from app.cache.cache_service import CacheService
    CacheService.invalidate_user_datasets(current_user.id)
    return {
        "dry_run": False,
        "original_dataset_id": dataset.id,
        "prepared_dataset_id": new_ds.id,
        "manifest": manifest,
    }


@router.get("/{dataset_id}/profile")
def get_dataset_profile(dataset_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.cache.cache_service import CacheService
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.user_id == current_user.id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    cached = CacheService.get_dataset_profile(dataset_id)
    if cached is not None:
        return cached
    if not dataset.profile_json:
        raise HTTPException(status_code=404, detail="Profile not generated yet")
    CacheService.set_dataset_profile(dataset_id, dataset.profile_json)
    return dataset.profile_json


@router.get("/{dataset_id}/relationships")
def get_dataset_relationships(dataset_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    from app.cache.cache_service import CacheService
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.user_id == current_user.id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    cached = CacheService.get_dataset_relationships(dataset_id)
    if cached is not None:
        return cached
    if not dataset.relationships_json:
        raise HTTPException(status_code=404, detail="Relationships not analyzed yet")
    CacheService.set_dataset_relationships(dataset_id, dataset.relationships_json)
    return dataset.relationships_json


@router.post("/{dataset_id}/generate")
def generate_synthetic_data(
    dataset_id: int,
    request: Optional[GenerateDatasetRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        logger.info(f"=" * 80)
        logger.info(f"📤 GENERATE REQUEST for dataset {dataset_id} from user {current_user.id}")
        logger.info("=" * 80)
        
        dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.user_id == current_user.id).first()
        if not dataset:
            logger.warning(f"Dataset {dataset_id} not found for user {current_user.id}")
            raise HTTPException(status_code=404, detail="Dataset not found")

        if not dataset.source_filename:
            logger.warning(f"Dataset {dataset_id} has no source file")
            raise HTTPException(
                status_code=422,
                detail="Source file is missing. Please re-upload the dataset.",
            )

        # Allow existing workspace dataset selection to configure evaluation options
        # without re-uploading or overwriting the reference dataset file itself.
        schema_data = dict(dataset.schema_json or {}) if isinstance(dataset.schema_json, dict) else {}
        eval_cfg = dict(schema_data.get("evaluation_config") or {})
        if request is not None:
            if request.evaluation_target is not None:
                eval_cfg["target_column"] = request.evaluation_target.strip() or None
            if request.evaluation_task is not None:
                eval_cfg["task_type"] = request.evaluation_task
            if request.evaluation_mode is not None:
                eval_cfg["evaluation_mode"] = request.evaluation_mode
            if request.acceptance_policy is not None:
                eval_cfg["acceptance_policy"] = request.acceptance_policy or "automatic"
            if request.intended_task is not None:
                eval_cfg["intended_task"] = request.intended_task
            if request.requested_generator is not None:
                eval_cfg["requested_generator"] = request.requested_generator.strip() or None
            if request.preparation_config is not None:
                eval_cfg["preparation_config"] = request.preparation_config
            schema_data["evaluation_config"] = eval_cfg
            dataset.schema_json = schema_data
            if request.prompt is not None and request.prompt.strip():
                dataset.prompt = request.prompt.strip()[:2000]
            db.commit()
            db.refresh(dataset)

        if not eval_cfg.get("acceptance_policy"):
            # New runs on legacy workspace datasets use the system-owned
            # baseline. Historical job reports and their decisions remain unchanged.
            eval_cfg["acceptance_policy"] = "automatic"
            schema_data["evaluation_config"] = eval_cfg
            dataset.schema_json = schema_data
            db.commit()

        # Gate generation on recorded dataset qualification when UNSUITABLE
        recorded_qual = ((schema_data.get("dataset_intelligence") or {}).get("qualification") or {})
        if (
            recorded_qual.get("qualification_status") == "UNSUITABLE"
            and eval_cfg.get("intended_task") != "robustness_test"
        ):
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Dataset qualification is UNSUITABLE for generation.",
                    "qualification_status": "UNSUITABLE",
                    "reasons": recorded_qual.get("reasons") or [],
                },
            )

        logger.info(f"Creating job for dataset {dataset_id} (name: {dataset.name})")
        
        job = Job(
            dataset_id=dataset.id,
            status=JobStatus.PENDING,
            current_step="queued",
            user_id=current_user.id
        )
        db.add(job)
        db.commit()
        db.refresh(job)

        from app.cache.cache_service import CacheService
        from app.cache.job_queue import enqueue_job
        CacheService.invalidate_user_datasets(current_user.id)
        CacheService.invalidate_job_status(job.id, dataset_id=dataset.id)
        enqueue_job(job.id)
        
        logger.info(f"✓ Job {job.id} created & pushed to Redis queue — worker woken immediately")
        logger.info("=" * 80)

        return {"message": "Generation job started", "job_id": job.id, "reference_dataset_id": dataset.id}
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error starting generation job for dataset {dataset_id}: {e}", exc_info=True)
        from app.core.error_sanitiser import raise_safe_http_error
        raise_safe_http_error(e, status_code=500, context="generate_synthetic_data")

@router.delete("/{dataset_id}")
def delete_dataset(dataset_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    Delete a dataset and all associated resources.
    
    Safety checks:
    1. Cannot delete if there are running or pending jobs
    2. Deletes all associated jobs (completed/failed)
    3. Cleans up Cloudinary files
    4. Transaction-safe deletion
    """
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.user_id == current_user.id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    
    # Check if there are any running or pending jobs for this dataset
    active_jobs = db.query(Job).filter(
        Job.dataset_id == dataset.id,
        Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING])
    ).all()
    
    if active_jobs:
        job_ids = [job.id for job in active_jobs]
        raise HTTPException(
            status_code=409,
            detail="Cannot delete dataset with active generation jobs. Please cancel or wait for jobs to complete first."
        )
    
    # Get all jobs for cleanup
    all_jobs = db.query(Job).filter(Job.dataset_id == dataset.id).all()
    
    # Clean up Cloudinary files for all jobs (synthetic data)
    for job in all_jobs:
        if job.synthetic_file_path and job.synthetic_file_path.startswith("http"):
            try:
                # Extract public_id from Cloudinary URL
                # Format: https://res.cloudinary.com/{cloud}/upload/{version}/{public_id}.{format}
                parts = job.synthetic_file_path.split("/upload/")
                if len(parts) >= 2:
                    # Get everything after /upload/, then split by first dot to remove version and extension
                    path_after_upload = parts[1]
                    # Remove version number (v1234567890) if present
                    if path_after_upload.startswith("v"):
                        path_parts = path_after_upload.split("/", 1)
                        if len(path_parts) == 2:
                            path_after_upload = path_parts[1]
                    # Remove extension
                    public_id = path_after_upload.rsplit(".", 1)[0]
                    cloud_storage.delete_file(public_id)
                    logger.info(f"Deleted Cloudinary file for job {job.id}: {public_id}")
            except Exception as e:
                logger.warning(f"Failed to delete Cloudinary file for job {job.id}: {e}")
    
    # Delete source file from Cloudinary if it's a URL
    if dataset.source_filename and dataset.source_filename.startswith("http"):
        try:
            parts = dataset.source_filename.split("/upload/")
            if len(parts) >= 2:
                path_after_upload = parts[1]
                if path_after_upload.startswith("v"):
                    path_parts = path_after_upload.split("/", 1)
                    if len(path_parts) == 2:
                        path_after_upload = path_parts[1]
                public_id = path_after_upload.rsplit(".", 1)[0]
                cloud_storage.delete_file(public_id)
                logger.info(f"Deleted Cloudinary source file for dataset {dataset.id}: {public_id}")
        except Exception as e:
            logger.warning(f"Failed to delete Cloudinary source file for dataset {dataset.id}: {e}")
    
    # Delete all associated jobs (CASCADE should handle this, but we're explicit for logging)
    deleted_job_count = db.query(Job).filter(Job.dataset_id == dataset.id).delete()
    logger.info(f"Deleted {deleted_job_count} jobs for dataset {dataset.id}")
    
    # Delete the dataset
    db.delete(dataset)
    db.commit()
    
    # Invalidate cache for this dataset and user list
    from app.cache.cache_service import CacheService
    CacheService.invalidate_dataset(dataset.id)
    CacheService.invalidate_user_datasets(current_user.id)
    
    logger.info(f"Successfully deleted dataset {dataset.id} and all associated resources")
    
    return {
        "status": "deleted",
        "dataset_id": dataset_id,
        "jobs_deleted": deleted_job_count
    }
