import hashlib
import json
import os
import platform
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

from app.graph.state import GraphState
from app.agents.generation_planner_agent import GenerationPlannerAgent
from app.agents.requirement_schema_agent import RequirementSchemaAgent
from app.agents.optimization_agent import OptimizationAgent
from app.tools.synthetic_generator import (
    GaussianCopulaGenerator, CTGANGenerator, TVAEGenerator,
    parse_row_count_from_prompt,
)
from app.tools.statistical_evaluator import evaluate_statistical_quality
from app.tools.schema_evaluator import evaluate_schema_fidelity
from app.tools.data_quality_evaluator import evaluate_data_quality
from app.tools.privacy_checker import evaluate_privacy_risk
from app.tools.ml_utility_evaluator import evaluate_ml_utility
from app.tools.robustness_evaluator import evaluate_robustness_constraints
from app.tools.evidently_evaluator import evaluate_with_evidently
from app.tools.provenance import (
    ProvenanceValidationError,
    build_provenance_metadata,
    compute_file_sha256,
    split_reference_for_strict_validation,
    validate_comparison_identity,
)
from app.tools.acceptance_policy import (
    evaluate_acceptance_policy,
    iteration_objective_key,
    summarize_iteration_objective,
)
from app.schemas.evaluation import (
    AcceptanceStatus,
    ComponentResult,
    EvaluationMode,
    EvaluationReport,
    EvaluationStatus,
    IterationRecord,
)
from app.core.logging import logger


def _plan_signature(plan: dict) -> str:
    payload = json.dumps(
        {
            "selected_model": str((plan or {}).get("selected_model", "")),
            "parameters": (plan or {}).get("parameters") or {},
            "random_seed": int((plan or {}).get("random_seed", 42)),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _create_generator(requested_model, parameters, allow_slow_models=None):
    """Resolve requested versus actually executable synthesizer explicitly."""
    actual_model = requested_model
    effective_input = parameters or {}
    fallback_reason = None
    if allow_slow_models is None:
        allow_slow_models = os.getenv("ALLOW_SLOW_MODELS", "false").lower() == "true"
    if actual_model in ("CTGAN", "TVAE") and not allow_slow_models:
        fallback_reason = "Slow model execution is disabled by ALLOW_SLOW_MODELS."
        actual_model = "GaussianCopula"
        effective_input = {}
    if actual_model == "GaussianCopula":
        generator = GaussianCopulaGenerator(parameters=effective_input)
    elif actual_model == "CTGAN":
        generator = CTGANGenerator(parameters=effective_input)
    elif actual_model == "TVAE":
        generator = TVAEGenerator(parameters=effective_input)
    else:
        fallback_reason = f"Unknown requested model: {actual_model}."
        actual_model = "GaussianCopula"
        generator = GaussianCopulaGenerator(parameters={})
    return generator, actual_model, fallback_reason


def _align_row_count(synthetic_df, target_row_count: int, seed: int = 42):
    """Align synthetic output rows BEFORE evaluation so the evaluated artifact is final."""
    import pandas as pd

    requested = min(max(int(target_row_count), 1), 30000)
    if len(synthetic_df) > requested:
        return synthetic_df.sample(n=requested, random_state=seed).reset_index(drop=True)
    if len(synthetic_df) < requested and len(synthetic_df) > 0:
        shortfall = requested - len(synthetic_df)
        extra = synthetic_df.sample(n=shortfall, replace=True, random_state=seed).reset_index(drop=True)
        return pd.concat([synthetic_df, extra], ignore_index=True).reset_index(drop=True)
    return synthetic_df.reset_index(drop=True)


def prepare_evaluation_split_node(state: GraphState) -> GraphState:
    """Create a strict train/holdout split BEFORE generator training when enabled."""
    evaluation_config = state.get("evaluation_config") or {}
    requested_mode = str(
        state.get("evaluation_mode")
        or evaluation_config.get("evaluation_mode")
        or EvaluationMode.STANDARD_REFERENCE.value
    ).strip().lower()
    if requested_mode not in {m.value for m in EvaluationMode}:
        requested_mode = EvaluationMode.STANDARD_REFERENCE.value
    state["evaluation_mode"] = requested_mode

    if requested_mode != EvaluationMode.STRICT_VALIDATION.value:
        state["holdout_isolated"] = False
        return state

    if state.get("train_data_path") and state.get("holdout_data_path"):
        if os.path.exists(state["train_data_path"]) and os.path.exists(state["holdout_data_path"]):
            state["holdout_isolated"] = True
            return state

    real_data_path = state.get("real_data_path")
    if not real_data_path or not os.path.exists(real_data_path):
        state["holdout_isolated"] = False
        return state

    import pandas as pd

    reference_df = pd.read_csv(real_data_path)
    test_size = float(evaluation_config.get("test_size", 0.2))
    validation_size = float(evaluation_config.get("validation_size", 0.0))
    seed = int(evaluation_config.get("random_seed", 42))
    target_column = evaluation_config.get("target_column")
    task_type = evaluation_config.get("task_type")

    try:
        split_result = split_reference_for_strict_validation(
            reference_df,
            test_size=test_size,
            validation_size=validation_size,
            random_seed=seed,
            target_column=target_column,
            task_type=task_type,
        )
    except Exception as exc:
        logger.warning(f"Strict validation split failed: {exc}. Falling back to standard_reference mode.")
        state["evaluation_mode"] = EvaluationMode.STANDARD_REFERENCE.value
        state["holdout_isolated"] = False
        state["split_metadata"] = {"split_performed_before_training": False, "error": str(exc)}
        return state

    if len(split_result) == 4:
        train_df, val_df, holdout_df, split_meta = split_result
        val_tmp = tempfile.NamedTemporaryFile(suffix="_val.csv", delete=False)
        val_df.to_csv(val_tmp.name, index=False)
        val_tmp.close()
        state["validation_data_path"] = val_tmp.name
    else:
        train_df, holdout_df, split_meta = split_result
        val_df = None

    train_tmp = tempfile.NamedTemporaryFile(suffix="_train.csv", delete=False)
    holdout_tmp = tempfile.NamedTemporaryFile(suffix="_holdout.csv", delete=False)
    train_df.to_csv(train_tmp.name, index=False)
    holdout_df.to_csv(holdout_tmp.name, index=False)
    train_tmp.close()
    holdout_tmp.close()

    state["train_data_path"] = train_tmp.name
    state["holdout_data_path"] = holdout_tmp.name
    state["split_metadata"] = split_meta
    state["holdout_isolated"] = True
    state["status_message"] = (
        f"Strict validation split ready: {len(train_df)} train"
        + (f" / {len(val_df)} validation" if val_df is not None else "")
        + f" / {len(holdout_df)} untouched holdout rows."
    )
    return state


def plan_generation_node(state: GraphState) -> GraphState:
    logger.info("Executing plan_generation_node...")

    if state.get("generation_plan"):
        return state  # already planned
        
    req = state.get("requirement")
    if req and req.strip() and not state.get("requirement_analysis"):
        logger.info("Extracting NLP constraints from requirement prompt...")
        try:
            req_agent = RequirementSchemaAgent()
            analysis = req_agent.analyze_requirement(req)
            state["requirement_analysis"] = analysis.model_dump()
        except Exception as e:
            logger.warning(f"Failed to extract NLP requirements: {e}. Proceeding without structured requirements.")
    
    # Try to get cached profile/relationships if not in state
    dataset_id = state.get("dataset_id")
    if dataset_id:
        from app.cache.cache_service import CacheService
        
        if not state.get("profile_json"):
            cached_profile = CacheService.get_dataset_profile(dataset_id)
            if cached_profile:
                logger.info(f"Using cached profile for dataset {dataset_id}")
                state["profile_json"] = cached_profile
        
        if not state.get("relationships_json"):
            cached_relationships = CacheService.get_dataset_relationships(dataset_id)
            if cached_relationships:
                logger.info(f"Using cached relationships for dataset {dataset_id}")
                state["relationships_json"] = cached_relationships

    planner = GenerationPlannerAgent()
    plan = planner.plan(
        schema_json=state.get("profile_json") or state.get("schema_json") or {},
        profile_json=state.get("profile_json") or {},
        relationships_json=state.get("relationships_json") or {},
        requirement=state.get("requirement"),  # Pass user's custom prompt
        requirement_analysis=state.get("requirement_analysis"), # Pass extracted NLP constraints
    )

    state["generation_plan"] = plan.model_dump()
    state["status_message"] = "Initial generation plan created."
    return state


def generate_data_node(state: GraphState) -> GraphState:
    logger.info("Executing generate_data_node...")
    try:
        # Ensure strict validation split runs even if caller invoked this node directly.
        if (
            state.get("evaluation_mode") == EvaluationMode.STRICT_VALIDATION.value
            and not state.get("train_data_path")
        ):
            state = prepare_evaluation_split_node(state)
        return _generate_data_node_impl(state)
    except Exception as e:
        logger.error(f"generate_data_node failed: {e}", exc_info=True)
        state["is_successful"] = False
        state["iteration"] = state.get("max_iterations", 1)
        state["status_message"] = f"Data generation failed: {str(e)[:300]}"
        return state


def _generate_data_node_impl(state: GraphState) -> GraphState:
    import pandas as pd

    plan = state["generation_plan"]
    requested_model = str(plan["selected_model"])
    params = plan.get("parameters") or {}
    random_seed = int(plan.get("random_seed", 42))

    # Track attempted plan signature to prevent duplicate optimization loops.
    attempted = list(state.get("attempted_plan_signatures") or [])
    sig = _plan_signature(plan)
    if sig not in attempted:
        attempted.append(sig)
    state["attempted_plan_signatures"] = attempted

    # STRICT ISOLATION: In strict_validation mode, fit ONLY on train_data_path.
    # The untouched holdout partition is NEVER read by this node.
    holdout_isolated = bool(
        state.get("evaluation_mode") == EvaluationMode.STRICT_VALIDATION.value
        and state.get("holdout_isolated")
        and state.get("train_data_path")
        and os.path.exists(state["train_data_path"])
    )
    if holdout_isolated:
        fit_source_path = state["train_data_path"]
        fit_source_role = "training_partition"
    else:
        fit_source_path = state.get("real_data_path")
        fit_source_role = "full_reference"

    if not fit_source_path or not os.path.exists(fit_source_path):
        raise ValueError(f"Training source path is missing or invalid: {fit_source_path}")
    real_df = pd.read_csv(fit_source_path)

    original_row_count = len(real_df)
    fit_df = real_df

    # Performance optimization: stratified sample cap for very large tables
    SAMPLE_THRESHOLD = 5000
    MAX_SAMPLE_SIZE = 5000
    if original_row_count > SAMPLE_THRESHOLD:
        sample_size = min(MAX_SAMPLE_SIZE, original_row_count)
        logger.info(f"Dataset has {original_row_count} rows. Using stratified sample of {sample_size} rows for model fitting.")
        try:
            categorical_cols = [col for col in real_df.columns if real_df[col].dtype == 'object' or real_df[col].nunique() < 50]
            if categorical_cols:
                from sklearn.model_selection import train_test_split
                fit_df, _ = train_test_split(
                    real_df,
                    train_size=sample_size,
                    stratify=real_df[categorical_cols[0]],
                    random_state=random_seed,
                )
            else:
                fit_df = real_df.sample(n=sample_size, random_state=random_seed)
        except Exception as e:
            logger.warning(f"Stratified sampling failed: {e}. Using random sampling.")
            fit_df = real_df.sample(n=sample_size, random_state=random_seed)

    generator, actual_model, fallback_reason = _create_generator(requested_model, params)
    if fallback_reason:
        logger.warning(f"Requested model '{requested_model}' resolved to '{actual_model}': {fallback_reason}")
    model_name = actual_model

    logger.info(f"Fitting {model_name} on {len(fit_df)} rows (source={fit_source_role})...")
    import concurrent.futures
    FIT_TIMEOUT_SECONDS = 600
    fit_started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(generator.fit, fit_df)
        try:
            future.result(timeout=FIT_TIMEOUT_SECONDS)
        except concurrent.futures.TimeoutError:
            raise RuntimeError(
                f"{model_name} model fitting exceeded {FIT_TIMEOUT_SECONDS}s timeout. "
                f"Try reducing MAX_ITERATIONS or dataset size."
            )
    fit_runtime_seconds = time.perf_counter() - fit_started

    prompt_row_count = parse_row_count_from_prompt(state.get("requirement"))
    profile_summary = (state.get("profile_json") or {}).get("summary", {})
    profile_row_count = profile_summary.get("row_count")

    if prompt_row_count:
        row_count = prompt_row_count
    elif profile_row_count:
        row_count = int(profile_row_count)
    else:
        row_count = original_row_count

    logger.info(f"Generating {row_count} rows...")
    sample_started = time.perf_counter()
    synthetic_df = generator.generate(num_rows=row_count, random_seed=random_seed)
    sample_runtime_seconds = time.perf_counter() - sample_started

    # Ensure exact row count alignment BEFORE saving & evaluating so the evaluated
    # CSV bytes are IDENTICAL to the published artifact (fixes B3).
    row_count_before_alignment = len(synthetic_df)
    if len(synthetic_df) != row_count:
        synthetic_df = _align_row_count(synthetic_df, row_count, seed=random_seed)

    tmp_file = tempfile.NamedTemporaryFile(suffix=".csv", delete=False)
    synthetic_df.to_csv(tmp_file.name, index=False)
    tmp_file.close()

    artifact_sha256 = compute_file_sha256(tmp_file.name)
    state["synthetic_data_path"] = tmp_file.name
    state["artifact_sha256"] = artifact_sha256
    try:
        from importlib.metadata import version
        sdv_version = version("sdv")
    except Exception:
        sdv_version = None

    state["generator_metadata"] = {
        "requested_generator": requested_model,
        "actual_generator": model_name,
        "fallback_reason": fallback_reason,
        "effective_parameters": generator.effective_parameters,
        "random_seed": random_seed,
        "sampling_seed_applied": bool(getattr(generator, "random_seed_applied", False)),
        "seed_scope": "SDV sampling state; model fitting may use library/framework randomness",
        "sdv_version": sdv_version,
        "fit_source_role": fit_source_role,
        "holdout_isolated_during_fit": holdout_isolated,
        "fit_row_count": int(len(fit_df)),
        "source_row_count": int(original_row_count),
        "raw_generated_row_count": int(row_count_before_alignment),
        "generated_row_count": int(len(synthetic_df)),
        "generated_column_count": int(len(synthetic_df.columns)),
        "artifact_sha256": artifact_sha256,
        "fit_runtime_seconds": fit_runtime_seconds,
        "sampling_runtime_seconds": sample_runtime_seconds,
    }
    state["status_message"] = (
        f"Generated {len(synthetic_df)} rows using {model_name} "
        f"(fitted on {len(fit_df)} rows from {fit_source_role})."
    )
    return state


def _wrap_component_result(component_name: str, payload: dict, elapsed: float, interpretation: str = "") -> ComponentResult:
    raw_status = str(payload.get("status", "UNKNOWN")).upper()
    try:
        status = EvaluationStatus(raw_status)
    except ValueError:
        status = EvaluationStatus.UNKNOWN
    metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
    if not metrics and component_name == "schema_fidelity":
        metrics = {
            "valid": payload.get("valid"),
            "issues": payload.get("issues", []),
            "real_row_count": payload.get("real_row_count"),
            "synthetic_row_count": payload.get("synthetic_row_count"),
        }
    elif not metrics and component_name == "statistical_fidelity":
        metrics = payload.get("summary") or {}
    return ComponentResult(
        component_name=component_name,
        status=status,
        metrics=metrics,
        interpretation=interpretation,
        warnings=list(payload.get("warnings") or []),
        errors=list(payload.get("errors") or []),
        limitations=list(payload.get("limitations") or []),
        execution_time_seconds=round(elapsed, 6),
        configuration=dict(payload.get("configuration") or {}),
        metadata={
            k: v for k, v in payload.items()
            if k not in {"status", "metrics", "warnings", "errors", "limitations", "configuration"}
        },
    )


def evaluate_data_node(state: GraphState) -> GraphState:
    logger.info("Executing evaluate_data_node...")
    evaluation_started = time.perf_counter()
    state["evaluation_status"] = EvaluationStatus.RUNNING.value
    try:
        return _evaluate_data_node_impl(state)
    except Exception as e:
        logger.error(f"evaluate_data_node failed: {e}", exc_info=True)
        failed_component = state.get("evaluation_component", "evaluation_pipeline")
        component_statuses = {
            "schema_fidelity": "NOT_RUN",
            "data_quality": "NOT_RUN",
            "statistical_fidelity": "NOT_RUN",
            "privacy_risk": "NOT_RUN",
            "ml_utility": "NOT_RUN",
            "robustness_constraints": "NOT_RUN",
            "evidently_drift": "NOT_RUN",
        }
        component_key = {
            "schema": "schema_fidelity",
            "data_quality": "data_quality",
            "statistical": "statistical_fidelity",
            "privacy": "privacy_risk",
            "ml_utility": "ml_utility",
            "robustness": "robustness_constraints",
            "evidently": "evidently_drift",
        }.get(failed_component)
        if component_key:
            component_statuses[component_key] = "FAILED"
        report = EvaluationReport(
            evaluation_run_id=state.get("evaluation_run_id") or str(uuid.uuid4()),
            evaluation_mode=state.get("evaluation_mode") or EvaluationMode.STANDARD_REFERENCE.value,
            evaluation_status=EvaluationStatus.FAILED,
            acceptance_status=AcceptanceStatus.UNDETERMINED,
            quality_accepted=None,
            failed_component=failed_component,
            error_message=str(e)[:500],
            errors=[{
                "component": failed_component,
                "message": str(e)[:500],
                "exception_type": type(e).__name__,
            }],
            component_statuses=component_statuses,
            execution_metadata={
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "runtime_seconds": time.perf_counter() - evaluation_started,
                "generator": state.get("generator_metadata") or {},
            },
            limitations=["Quality was not evaluated successfully; no quality acceptance decision was made."],
        )
        state["evaluation_status"] = EvaluationStatus.FAILED.value
        state["acceptance_status"] = AcceptanceStatus.UNDETERMINED.value
        state["quality_accepted"] = None
        state["is_successful"] = False
        state["evaluation_report"] = report.model_dump(mode="json")
        state["evaluation_summary"] = "Evaluation failed; generated data was not quality-evaluated."
        state["status_message"] = f"Evaluation failed: {str(e)[:200]}"
        return state


def _evaluate_data_node_impl(state: GraphState) -> GraphState:
    import pandas as pd

    evaluation_started = time.perf_counter()
    evaluation_run_id = state.get("evaluation_run_id") or str(uuid.uuid4())
    state["evaluation_run_id"] = evaluation_run_id

    real_data_path = state.get("real_data_path")
    synth_data_path = state.get("synthetic_data_path")

    if not real_data_path or not os.path.exists(real_data_path):
        raise ValueError(f"real_data_path is invalid: {real_data_path}")
    if not synth_data_path or not os.path.exists(synth_data_path):
        raise ValueError(f"synthetic_data_path is invalid: {synth_data_path}")

    # Enforce explicit identity & integrity checks before touching metrics.
    prior_provenance = state.get("provenance_metadata") or {}
    reference_dataset_id = state.get("reference_dataset_id")
    if reference_dataset_id is None:
        reference_dataset_id = state.get("dataset_id")
    synthetic_dataset_id = state.get("synthetic_dataset_id")
    generation_job_id = state.get("generation_job_id")
    expected_ref_sha = state.get("reference_sha256") or prior_provenance.get("reference_sha256")

    state["evaluation_component"] = "provenance_guard"
    validate_comparison_identity(
        reference_dataset_id=reference_dataset_id,
        synthetic_dataset_id=synthetic_dataset_id,
        generation_job_id=generation_job_id,
        expected_job_id=prior_provenance.get("generation_job_id"),
        reference_file_path=real_data_path,
        expected_reference_sha256=expected_ref_sha,
        provenance_metadata=prior_provenance or None,
    )

    real_df = pd.read_csv(real_data_path)
    synth_df = pd.read_csv(synth_data_path)

    # Check if strict_validation pre-split partitions exist
    train_data_path = state.get("train_data_path")
    holdout_data_path = state.get("holdout_data_path")
    has_presplit = bool(
        state.get("evaluation_mode") == EvaluationMode.STRICT_VALIDATION.value
        and state.get("holdout_isolated")
        and train_data_path and holdout_data_path
        and os.path.exists(train_data_path) and os.path.exists(holdout_data_path)
    )
    train_df = pd.read_csv(train_data_path) if has_presplit else None
    holdout_df = pd.read_csv(holdout_data_path) if has_presplit else None

    # Use training partition as reference for statistical/privacy/data-quality comparisons
    # when strict_validation is active, so holdout rows never leak into diagnostics either.
    comparison_ref_df = train_df if has_presplit else real_df
    evaluation_mode = (
        EvaluationMode.STRICT_VALIDATION.value if has_presplit else EvaluationMode.STANDARD_REFERENCE.value
    )
    state["evaluation_mode"] = evaluation_mode

    evaluation_config = state.get("evaluation_config") or {}
    component_errors = []
    component_timings = {}

    def evaluate_component(name, evaluator, *, internal_only=False):
        state["evaluation_component"] = name
        t0 = time.perf_counter()
        try:
            res = evaluator()
            component_timings[name] = time.perf_counter() - t0
            return res
        except Exception as exc:
            component_timings[name] = time.perf_counter() - t0
            error = {
                "component": name,
                "message": str(exc)[:500],
                "exception_type": type(exc).__name__,
            }
            if not internal_only:
                component_errors.append(error)
            logger.error(f"{name} evaluation failed: {exc}", exc_info=True)
            return {
                "status": "FAILED",
                "errors": [error] if not internal_only else [],
                "limitations": [f"{name} metrics were not produced because evaluation raised an exception."],
            }

    schema_result = evaluate_component(
        "schema", lambda: evaluate_schema_fidelity(comparison_ref_df, synth_df)
    )
    data_quality_result = evaluate_component(
        "data_quality",
        lambda: evaluate_data_quality(
            comparison_ref_df,
            synth_df,
            schema_result=schema_result if schema_result.get("status") != "FAILED" else None,
        ),
    )
    stat_result = evaluate_component(
        "statistical",
        lambda: evaluate_statistical_quality(
            comparison_ref_df,
            synth_df,
            schema_result=schema_result if schema_result.get("status") != "FAILED" else None,
        ),
    )
    priv_result = evaluate_component(
        "privacy",
        lambda: evaluate_privacy_risk(
            comparison_ref_df,
            synth_df,
            sample_size=int(evaluation_config.get("privacy_sample_size", 1000)),
            random_seed=int(evaluation_config.get("random_seed", 42)),
            quasi_identifiers=evaluation_config.get("quasi_identifiers"),
            sensitive_attributes=evaluation_config.get("sensitive_attributes"),
        ),
    )
    ml_result = evaluate_component(
        "ml_utility",
        lambda: evaluate_ml_utility(
            comparison_ref_df,
            synth_df,
            target_column=evaluation_config.get("target_column"),
            task_type=evaluation_config.get("task_type"),
            random_seed=int(evaluation_config.get("random_seed", 42)),
            random_seeds=evaluation_config.get("ml_seeds"),
            test_size=float(evaluation_config.get("test_size", 0.2)),
            real_train_data=train_df,
            real_test_data=holdout_df,
            holdout_isolated=has_presplit,
            match_training_size=bool(evaluation_config.get("match_training_size", False)),
            enabled=evaluation_config.get("ml_utility_enabled", True),
        ),
    )
    robustness_result = evaluate_component(
        "robustness",
        lambda: evaluate_robustness_constraints(
            comparison_ref_df,
            synth_df,
            constraints=evaluation_config.get("constraints"),
        ),
    )
    evidently_result = evaluate_component(
        "evidently",
        lambda: evaluate_with_evidently(comparison_ref_df, synth_df),
        internal_only=True,
    )
    state.pop("evaluation_component", None)

    component_statuses = {
        "schema_fidelity": schema_result.get("status", "UNKNOWN"),
        "data_quality": data_quality_result.get("status", "UNKNOWN"),
        "statistical_fidelity": stat_result.get("status", "UNKNOWN"),
        "privacy_risk": priv_result.get("status", "UNKNOWN"),
        "ml_utility": ml_result.get("status", "UNKNOWN"),
        "robustness_constraints": robustness_result.get("status", "UNKNOWN"),
        "evidently_drift": evidently_result.get("status", "UNKNOWN"),
    }

    customer_component_keys = (
        "schema_fidelity",
        "data_quality",
        "statistical_fidelity",
        "privacy_risk",
        "ml_utility",
        "robustness_constraints",
    )
    if component_errors:
        evaluation_status = EvaluationStatus.FAILED.value
    elif any(component_statuses[k] in {"INCOMPLETE", "FAILED"} for k in customer_component_keys):
        evaluation_status = EvaluationStatus.INCOMPLETE.value
    else:
        evaluation_status = EvaluationStatus.COMPLETED.value

    for result in (schema_result, data_quality_result, stat_result, priv_result, ml_result, robustness_result):
        for error in result.get("errors", []):
            if error not in component_errors:
                component_errors.append(error)

    # Evaluate explicit, configurable acceptance policy (never an opaque score!).
    policy_config = evaluation_config.get("acceptance_policy")
    acceptance_decision = evaluate_acceptance_policy(
        evaluation_status=evaluation_status,
        evaluation_mode=evaluation_mode,
        schema_details=schema_result,
        statistical_details=stat_result,
        privacy_details=priv_result,
        ml_utility_details=ml_result,
        robustness_details=robustness_result,
        policy=policy_config,
        holdout_isolated=has_presplit,
    )
    acceptance_status = acceptance_decision.status.value
    quality_accepted = acceptance_decision.accepted

    artifact_sha256 = state.get("artifact_sha256") or compute_file_sha256(synth_data_path)
    actual_ref_sha256 = expected_ref_sha or compute_file_sha256(real_data_path)
    generator_meta = state.get("generator_metadata") or {}
    prior_provenance = state.get("provenance_metadata") or {}
    val_rows = (state.get("split_metadata") or {}).get("validation_rows") if has_presplit else None
    preserved_extra = {
        k: prior_provenance.get(k)
        for k in (
            "dataset_name", "dataset_description", "dataset_purpose",
            "evaluation_permission_granted", "authenticity_status",
            "benchmark_id", "benchmark_source", "benchmark_url",
            "license", "citation", "benchmark_version", "download_timestamp",
        )
        if prior_provenance.get(k) is not None
    }
    provenance = build_provenance_metadata(
        frame=real_df,
        dataset_role=prior_provenance.get("dataset_role", "reference"),
        origin=prior_provenance.get("origin", "user_upload"),
        provenance_declaration=prior_provenance.get("provenance_declaration", "unknown_provenance"),
        upload_timestamp=prior_provenance.get("upload_timestamp"),
        reference_dataset_id=reference_dataset_id,
        synthetic_dataset_id=synthetic_dataset_id,
        generation_job_id=generation_job_id,
        reference_sha256=actual_ref_sha256,
        artifact_sha256=artifact_sha256,
        evaluation_mode=evaluation_mode,
        evaluation_run_id=evaluation_run_id,
        holdout_isolated=has_presplit,
        train_rows=len(train_df) if has_presplit else None,
        validation_rows=val_rows,
        holdout_rows=len(holdout_df) if has_presplit else None,
        generator_name=generator_meta.get("actual_generator") or generator_meta.get("requested_generator"),
        generator_version=generator_meta.get("sdv_version"),
        generation_configuration=generator_meta.get("effective_parameters") or {},
        evaluation_configuration={
            "target_column": evaluation_config.get("target_column"),
            "task_type": evaluation_config.get("task_type"),
            "random_seed": int(evaluation_config.get("random_seed", 42)),
            "evaluation_mode": evaluation_mode,
            "policy_profile": acceptance_decision.policy_profile,
        },
        extra_fields=preserved_extra,
    )

    dependency_versions = {}
    try:
        from importlib.metadata import version
        for package in ("pandas", "numpy", "scipy", "scikit-learn", "sdv", "evidently"):
            try:
                dependency_versions[package] = version(package)
            except Exception:
                dependency_versions[package] = None
    except Exception:
        dependency_versions = {}

    execution_metadata = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "runtime_seconds": time.perf_counter() - evaluation_started,
        "component_timings_seconds": component_timings,
        "real_dimensions": {"rows": int(len(comparison_ref_df)), "columns": int(len(comparison_ref_df.columns))},
        "uploaded_reference_dimensions": {"rows": int(len(real_df)), "columns": int(len(real_df.columns))},
        "synthetic_dimensions": {"rows": int(len(synth_df)), "columns": int(len(synth_df.columns))},
        "artifact_sha256": artifact_sha256,
        "split_metadata": state.get("split_metadata"),
        "evaluation_configuration": {
            "target_column": evaluation_config.get("target_column"),
            "task_type": evaluation_config.get("task_type"),
            "random_seed": int(evaluation_config.get("random_seed", 42)),
            "evaluation_mode": evaluation_mode,
            "policy_profile": acceptance_decision.policy_profile,
        },
        "generator": generator_meta,
        "dependency_versions": dependency_versions,
        "runtime_environment": {
            "platform": platform.platform(),
            "python_version": sys.version.split()[0],
            "logical_cpu_count": os.cpu_count(),
        },
    }

    components = {
        "schema_fidelity": _wrap_component_result(
            "schema_fidelity", schema_result, component_timings.get("schema", 0.0),
            "Structural alignment between reference and synthetic tables.",
        ),
        "data_quality": _wrap_component_result(
            "data_quality", data_quality_result, component_timings.get("data_quality", 0.0),
            "Duplicates, missingness patterns, invalid values, and rare-category preservation.",
        ),
        "statistical_fidelity": _wrap_component_result(
            "statistical_fidelity", stat_result, component_timings.get("statistical", 0.0),
            "Univariate distribution distances and pairwise relationship preservation.",
        ),
        "privacy_risk": _wrap_component_result(
            "privacy_risk", priv_result, component_timings.get("privacy", 0.0),
            "Empirical exact-match, rare-record, and complete-record Gower distance indicators.",
        ),
        "ml_utility": _wrap_component_result(
            "ml_utility", ml_result, component_timings.get("ml_utility", 0.0),
            "Task-specific TRTR vs TSTR downstream predictive utility.",
        ),
        "robustness_constraints": _wrap_component_result(
            "robustness_constraints", robustness_result, component_timings.get("robustness", 0.0),
            "Numeric range, domain membership, non-null, and explicit constraint checks.",
        ),
    }

    all_warnings = []
    for comp in components.values():
        all_warnings.extend(comp.warnings)

    current_iteration = int(state.get("iteration", 0))
    history = list(state.get("iteration_history") or [])
    report_preview = {
        "acceptance_status": acceptance_status,
        "acceptance_decision": acceptance_decision.model_dump(mode="json"),
        "privacy_details": priv_result,
        "schema_details": schema_result,
        "robustness_details": robustness_result,
        "ml_utility_details": ml_result,
    }
    record = IterationRecord(
        iteration=current_iteration,
        plan=dict(state.get("generation_plan") or {}),
        generator_metadata=generator_meta,
        artifact_sha256=artifact_sha256,
        evaluation_status=evaluation_status,
        acceptance_status=acceptance_status,
        quality_accepted=quality_accepted,
        component_statuses=component_statuses,
        objective_summary=summarize_iteration_objective(report_preview),
        is_best=False,
    ).model_dump(mode="json")
    history.append(record)

    # Compare iterations deterministically using lexicographic policy objective.
    best_report = state.get("best_evaluation_report")
    is_new_best = best_report is None or (
        iteration_objective_key(report_preview) > iteration_objective_key(best_report)
    )
    if is_new_best:
        best_iteration = current_iteration
        state["best_synthetic_data_path"] = synth_data_path
        state["best_iteration"] = best_iteration
    else:
        best_iteration = state.get("best_iteration", 0)

    for entry in history:
        entry["is_best"] = entry.get("iteration") == best_iteration

    summary = acceptance_decision.summary or (
        f"Evaluation {evaluation_status.lower()}; acceptance is {acceptance_status.lower()}."
    )

    report = EvaluationReport(
        evaluation_run_id=evaluation_run_id,
        evaluation_mode=evaluation_mode,
        evaluation_status=evaluation_status,
        acceptance_status=acceptance_status,
        quality_accepted=quality_accepted,
        failed_component=component_errors[0]["component"] if component_errors else None,
        error_message=component_errors[0]["message"] if component_errors else None,
        components=components,
        statistical_details=stat_result,
        schema_details=schema_result,
        data_quality_details=data_quality_result,
        privacy_details=priv_result,
        ml_utility_details=ml_result,
        robustness_details=robustness_result,
        evidently_details=evidently_result,
        component_statuses=component_statuses,
        errors=component_errors,
        warnings=all_warnings,
        execution_metadata=execution_metadata,
        provenance=provenance,
        acceptance_decision=acceptance_decision.model_dump(mode="json"),
        iteration_history=history,
        best_iteration=best_iteration,
        limitations=[
            "Component completion does not imply quality acceptance; acceptance follows the explicit configured policy.",
            "Privacy indicators are empirical and do not provide formal anonymity or differential-privacy guarantees.",
            "ML utility is task-specific and cannot establish universal synthetic data quality.",
        ],
    )
    report_dict = report.model_dump(mode="json")

    if is_new_best:
        state["best_evaluation_report"] = report_dict
        state["best_evaluation_summary"] = summary
    elif isinstance(best_report, dict):
        # Keep the best report's iteration history up to date.
        best_report["iteration_history"] = history
        best_report["best_iteration"] = best_iteration
        state["best_evaluation_report"] = best_report

    state["iteration_history"] = history
    state["evaluation_report"] = report_dict
    state["evaluation_status"] = evaluation_status
    state["acceptance_status"] = acceptance_status
    state["quality_accepted"] = quality_accepted
    state["evaluation_summary"] = summary
    state["is_successful"] = bool(quality_accepted is True)
    state["iteration"] = current_iteration + 1
    state["status_message"] = summary
    return state


def optimize_plan_node(state: GraphState) -> GraphState:
    logger.info("Executing optimize_plan_node...")

    optimizer = OptimizationAgent()
    try:
        opt_plan = optimizer.optimize(
            current_plan=state["generation_plan"],
            evaluation_report=state["evaluation_report"],
            iteration=state["iteration"],
            max_iterations=state["max_iterations"],
        )
    except Exception as e:
        logger.error(f"OptimizationAgent failed: {e}. Ending workflow.")
        state["iteration"] = state.get("max_iterations", 1)
        state["status_message"] = f"Optimization stopped because agent failed: {e}"
        return state

    if opt_plan.action == "fail":
        state["iteration"] = state.get("max_iterations", 1)
        state["status_message"] = f"Optimization stopped: {opt_plan.reasoning}"
        return state

    allow_slow = os.getenv("ALLOW_SLOW_MODELS", "false").lower() == "true"
    candidate_model = opt_plan.new_model
    if candidate_model in ("CTGAN", "TVAE") and not allow_slow:
        logger.warning(
            f"Optimization requested '{candidate_model}' while ALLOW_SLOW_MODELS=false; stopping loop."
        )
        state["iteration"] = state.get("max_iterations", 1)
        state["status_message"] = (
            f"Optimization stopped: requested model '{candidate_model}' is disabled by ALLOW_SLOW_MODELS."
        )
        return state

    next_plan = dict(state.get("generation_plan") or {})
    next_plan["selected_model"] = candidate_model
    next_plan["parameters"] = opt_plan.new_parameters or {}
    next_plan["random_seed"] = int(next_plan.get("random_seed", 42)) + int(state.get("iteration", 1))

    attempted = set(state.get("attempted_plan_signatures") or [])
    if _plan_signature(next_plan) in attempted:
        logger.warning("Optimization proposed an already-attempted plan signature; stopping loop to prevent cycles.")
        state["iteration"] = state.get("max_iterations", 1)
        state["status_message"] = "Optimization stopped: proposed plan duplicates a previous iteration."
        return state

    state["generation_plan"] = next_plan
    state["status_message"] = (
        f"Optimized plan for iteration {state.get('iteration')}: {candidate_model} ({opt_plan.action})."
    )
    return state
