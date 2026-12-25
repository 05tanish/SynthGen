"""Explicit, configurable, use-case-aware acceptance policy engine.

No weighted universal score is manufactured. Each policy criterion maps to an
observable metric and records PASS, FAIL, UNDETERMINED, or SKIPPED with an
explicit explanation.
"""

from typing import Any, Dict, List, Optional, Tuple

from app.schemas.evaluation import (
    AcceptanceDecision,
    AcceptancePolicy,
    AcceptanceStatus,
    EvaluationMode,
    EvaluationStatus,
    EvidenceCategory,
    PolicyCheckResult,
    ReleaseStatus,
)


def classify_evidence_category(
    *,
    evaluation_mode: str,
    holdout_isolated: bool,
    origin: Optional[str] = None,
    reference_source: Optional[str] = None,
) -> str:
    """Classify evaluation evidence into one of four explicit, non-interchangeable categories.

    A_UPLOADED_STRICT:        User-uploaded reference + isolated pre-training holdout.
    B_PROMPT_SEED_STRICT:     LLM-generated prompt seed + isolated pre-training holdout.
    C_STANDARD_REFERENCE:     No independently isolated pre-training holdout.
    D_INDEPENDENT_BENCHMARK:  Public/independent benchmark + isolated pre-training holdout.
    """
    src = (reference_source or origin or "").lower()
    if src == "public_benchmark_registry" and holdout_isolated:
        return EvidenceCategory.D_INDEPENDENT_BENCHMARK.value
    if (evaluation_mode == EvaluationMode.PROMPT_SEED.value or src in {"prompt_seed", "llm_generated_seed"}) and holdout_isolated:
        return EvidenceCategory.B_PROMPT_SEED_STRICT.value
    if evaluation_mode == EvaluationMode.STRICT_VALIDATION.value and holdout_isolated:
        return EvidenceCategory.A_UPLOADED_STRICT.value
    return EvidenceCategory.C_STANDARD_REFERENCE.value


POLICY_PROFILES: Dict[str, Dict[str, Any]] = {
    "none": {},
    # System-owned baseline for ordinary runs. It checks exact, observable
    # structural requirements and zero exact row copies only. No universal
    # distribution or ML score cutoff is inferred; expert profiles remain selectable.
    "automatic": {
        "require_schema_valid": True,
        "require_no_missing_columns": True,
        "require_no_incompatible_types": True,
    },
    "schema_conformance": {
        "require_schema_valid": True,
        "require_no_missing_columns": True,
        "require_no_incompatible_types": True,
        "max_constraint_violation_rate": 0.0,
    },
    "general": {
        "require_schema_valid": True,
        "require_no_missing_columns": True,
        "require_no_incompatible_types": True,
        "max_constraint_violation_rate": 0.05,
        "max_exact_match_rate": 0.05,
    },
    "privacy_sensitive": {
        "require_schema_valid": True,
        "require_no_missing_columns": True,
        "require_no_incompatible_types": True,
        "max_exact_match_rate": 0.0,
        "min_nn_distance_p05": 0.05,
    },
    "ml_development": {
        "require_schema_valid": True,
        "require_no_missing_columns": True,
        "require_no_incompatible_types": True,
        "require_ml_utility": True,
        "require_strict_validation_for_ml": True,
        "allowed_evidence_categories": [
            EvidenceCategory.A_UPLOADED_STRICT.value,
            EvidenceCategory.D_INDEPENDENT_BENCHMARK.value,
        ],
        "max_trtr_tstr_f1_drop": 0.15,
        "max_trtr_tstr_r2_drop": 0.20,
    },
    "prompt_seed_consistency": {
        "require_schema_valid": True,
        "require_no_missing_columns": True,
        "require_no_incompatible_types": True,
        "require_ml_utility": True,
        "require_strict_validation_for_ml": False,
        "allowed_evidence_categories": [
            EvidenceCategory.B_PROMPT_SEED_STRICT.value,
            EvidenceCategory.A_UPLOADED_STRICT.value,
            EvidenceCategory.D_INDEPENDENT_BENCHMARK.value,
        ],
        "max_trtr_tstr_f1_drop": 0.20,
        "max_trtr_tstr_r2_drop": 0.25,
    },
    "independent_benchmark_required": {
        "require_schema_valid": True,
        "require_no_missing_columns": True,
        "require_no_incompatible_types": True,
        "require_independent_benchmark": True,
        "max_trtr_tstr_f1_drop": 0.15,
        "max_trtr_tstr_r2_drop": 0.20,
    },
}


def resolve_acceptance_policy(raw_policy: Any) -> AcceptancePolicy:
    """Resolve a profile name, dict, or AcceptancePolicy model."""
    if isinstance(raw_policy, AcceptancePolicy):
        return raw_policy
    if isinstance(raw_policy, str):
        profile = raw_policy.strip().lower() or "none"
        defaults = POLICY_PROFILES.get(profile, {})
        return AcceptancePolicy(profile=profile, **defaults)
    if isinstance(raw_policy, dict) and raw_policy:
        profile = str(raw_policy.get("profile", "custom")).strip().lower() or "custom"
        merged = {**POLICY_PROFILES.get(profile, {}), **raw_policy, "profile": profile}
        return AcceptancePolicy(**merged)
    return AcceptancePolicy(profile="none")


def automatic_policy_for_context(
    raw_policy: Any,
    *,
    intended_task: Optional[str],
    target_column: Optional[str],
    task_type: Optional[str],
) -> Any:
    """Select the existing ML requirements only for an explicit ML use case
    with an identified target and supported task. Other purposes use the
    automatic structural/value baseline without invented score cutoffs.
    """
    if (
        str(raw_policy or "").strip().lower() != "automatic"
        or intended_task != "ml_benchmark"
        or not target_column
        or task_type not in {"classification", "regression"}
    ):
        return raw_policy
    return {
        "profile": "automatic",
        **POLICY_PROFILES["ml_development"],
    }


def evaluate_acceptance_policy(
    *,
    evaluation_status: str,
    evaluation_mode: str,
    schema_details: Dict[str, Any],
    statistical_details: Dict[str, Any],
    privacy_details: Dict[str, Any],
    ml_utility_details: Dict[str, Any],
    robustness_details: Dict[str, Any],
    data_quality_details: Optional[Dict[str, Any]] = None,
    policy: Any = None,
    holdout_isolated: bool = False,
    requested_evaluation_mode: Optional[str] = None,
    strict_split_failed: bool = False,
    strict_split_error: Optional[str] = None,
    origin: Optional[str] = None,
    reference_source: Optional[str] = None,
    benchmark_evaluation_details: Optional[Dict[str, Any]] = None,
) -> AcceptanceDecision:
    """Evaluate a structured report against an explicit AcceptancePolicy.

    Incomplete or failed evaluations can never be marked ACCEPTED. If no
    policy profile is configured, the decision is explicitly UNDETERMINED.
    If strict_validation was requested and failed to isolate holdout data,
    policies requiring strict validation fail closed and never accept.
    """
    evidence_category = classify_evidence_category(
        evaluation_mode=evaluation_mode,
        holdout_isolated=holdout_isolated,
        origin=origin,
        reference_source=reference_source,
    )
    resolved = resolve_acceptance_policy(policy)
    if resolved.profile == "none":
        return AcceptanceDecision(
            status=AcceptanceStatus.UNDETERMINED,
            accepted=None,
            policy_profile="none",
            policy_configured=False,
            evidence_category=evidence_category,
            checks=[],
            reasons=["No acceptance policy profile was configured for this run."],
            summary="Acceptance undetermined: no use-case policy configured.",
        )

    if strict_split_failed and (
        resolved.require_strict_validation
        or resolved.require_strict_validation_for_ml
        or requested_evaluation_mode in {
            EvaluationMode.STRICT_VALIDATION.value,
            EvaluationMode.PROMPT_SEED.value,
        }
    ):
        reason = strict_split_error or "Strict validation split could not be performed before generator fitting."
        return AcceptanceDecision(
            status=AcceptanceStatus.REJECTED if resolved.require_strict_validation else AcceptanceStatus.UNDETERMINED,
            accepted=False if resolved.require_strict_validation else None,
            policy_profile=resolved.profile,
            policy_configured=True,
            evidence_category=evidence_category,
            checks=[
                PolicyCheckResult(
                    criterion="strict_validation_holdout",
                    component="provenance_guard",
                    status="FAIL" if resolved.require_strict_validation else "UNDETERMINED",
                    actual_value="split_failed",
                    threshold=requested_evaluation_mode or EvaluationMode.STRICT_VALIDATION.value,
                    direction="must isolate holdout before fitting",
                    reason=f"Strict split failed closed: {reason}",
                )
            ],
            reasons=[f"Strict split failed closed: {reason}"],
            summary=f"Not accepted under '{resolved.profile}' policy: pre-training split failed closed.",
        )

    if evaluation_status in {EvaluationStatus.FAILED.value, EvaluationStatus.UNKNOWN.value}:
        return AcceptanceDecision(
            status=AcceptanceStatus.UNDETERMINED,
            accepted=None,
            policy_profile=resolved.profile,
            policy_configured=True,
            evidence_category=evidence_category,
            checks=[],
            reasons=[f"Evaluation status is {evaluation_status}; acceptance cannot be decided."],
            summary=f"Acceptance undetermined because evaluation status is {evaluation_status}.",
        )

    checks: List[PolicyCheckResult] = []

    # 0a. Explicit evidence-category compatibility check
    if resolved.allowed_evidence_categories:
        ev_ok = evidence_category in resolved.allowed_evidence_categories
        checks.append(PolicyCheckResult(
            criterion="evidence_category_allowed",
            component="provenance_guard",
            status="PASS" if ev_ok else "UNDETERMINED",
            actual_value=evidence_category,
            threshold=resolved.allowed_evidence_categories,
            direction="must be in allowed categories",
            reason=(
                f"Evidence category '{evidence_category}' is accepted by policy '{resolved.profile}'."
                if ev_ok else (
                    f"Evidence category '{evidence_category}' is not sufficient for policy '{resolved.profile}' "
                    f"(requires one of {resolved.allowed_evidence_categories})."
                )
            ),
        ))

    # 0. Strict validation requirement across the whole policy
    if resolved.require_strict_validation:
        ok = (
            evaluation_mode == EvaluationMode.STRICT_VALIDATION.value
            and holdout_isolated
            and not strict_split_failed
        )
        checks.append(PolicyCheckResult(
            criterion="require_strict_validation",
            component="provenance_guard",
            status="PASS" if ok else "FAIL",
            actual_value={"evaluation_mode": evaluation_mode, "holdout_isolated": holdout_isolated},
            threshold={"evaluation_mode": EvaluationMode.STRICT_VALIDATION.value, "holdout_isolated": True},
            direction="must isolate holdout before fitting",
            reason=(
                "Strict validation holdout isolation was established before generator fitting."
                if ok else "Policy requires strict_validation with holdout isolation, which was not established."
            ),
        ))

    # 1. Schema checks
    schema_status = schema_details.get("status", "UNKNOWN")
    if resolved.require_schema_valid:
        if schema_status != "COMPLETED":
            checks.append(PolicyCheckResult(
                criterion="schema_valid",
                component="schema_fidelity",
                status="UNDETERMINED",
                actual_value=schema_status,
                threshold=True,
                reason="Schema evaluation did not complete.",
            ))
        else:
            valid = bool(schema_details.get("valid", False))
            checks.append(PolicyCheckResult(
                criterion="schema_valid",
                component="schema_fidelity",
                status="PASS" if valid else "FAIL",
                actual_value=valid,
                threshold=True,
                direction="must be true",
                reason="No schema issues detected." if valid else f"Schema issues: {schema_details.get('issues', [])}",
            ))
    if resolved.require_no_missing_columns and schema_status == "COMPLETED":
        missing = schema_details.get("missing_columns", [])
        checks.append(PolicyCheckResult(
            criterion="no_missing_columns",
            component="schema_fidelity",
            status="PASS" if not missing else "FAIL",
            actual_value=len(missing),
            threshold=0,
            direction="must equal 0",
            reason="All reference columns are present." if not missing else f"Missing columns: {missing}",
        ))
    if resolved.require_no_incompatible_types and schema_status == "COMPLETED":
        incompatible = [
            c["column"] for c in schema_details.get("columns", [])
            if c.get("type_compatible") is False
        ]
        checks.append(PolicyCheckResult(
            criterion="no_incompatible_types",
            component="schema_fidelity",
            status="PASS" if not incompatible else "FAIL",
            actual_value=len(incompatible),
            threshold=0,
            direction="must equal 0",
            reason="All shared column type families match." if not incompatible else f"Incompatible columns: {incompatible}",
        ))

    # Automatic baseline requirements use exact structural/value checks. They
    # do not impose arbitrary distribution, privacy, or ML score thresholds.
    if resolved.profile == "automatic":
        quality = data_quality_details or {}
        quality_metrics = quality.get("metrics") or {}
        invalid_values = (quality_metrics.get("invalid_values") or {}).get(
            "total_invalid_or_non_finite_numeric"
        )
        if quality.get("status") != "COMPLETED" or invalid_values is None:
            checks.append(PolicyCheckResult(
                criterion="valid_generated_values",
                component="data_quality",
                status="UNDETERMINED",
                actual_value=quality.get("status", "UNKNOWN"),
                threshold=0,
                direction="must contain no invalid numeric values",
                reason="The generated-value check did not complete, so value quality could not be confirmed.",
            ))
        else:
            invalid_values = int(invalid_values)
            checks.append(PolicyCheckResult(
                criterion="valid_generated_values",
                component="data_quality",
                status="PASS" if invalid_values == 0 else "FAIL",
                actual_value=invalid_values,
                threshold=0,
                direction="must equal 0",
                reason=(
                    "No invalid numeric values were detected."
                    if invalid_values == 0
                    else f"{invalid_values} generated numeric value(s) could not be read as valid numbers."
                ),
            ))

        robustness_metrics = robustness_details.get("metrics") or {}
        constraints_checked = robustness_metrics.get("total_constraints_checked")
        if constraints_checked is not None and int(constraints_checked) > 0:
            failed_constraints = robustness_metrics.get("failed_constraints")
            if robustness_details.get("status") != "COMPLETED" or failed_constraints is None:
                constraint_status = "UNDETERMINED"
                reason = "Detected data constraints could not all be checked."
            else:
                constraint_status = "PASS" if int(failed_constraints) == 0 else "FAIL"
                reason = (
                    "All detected data constraints passed."
                    if int(failed_constraints) == 0
                    else f"{int(failed_constraints)} detected data constraint(s) were not met."
                )
            checks.append(PolicyCheckResult(
                criterion="detected_constraints",
                component="robustness_constraints",
                status=constraint_status,
                actual_value=failed_constraints,
                threshold=0,
                direction="failed constraints must equal 0",
                reason=reason,
            ))

        privacy = privacy_details or {}
        exact_matches = ((privacy.get("metrics") or {}).get("exact_match") or {}).get(
            "synthetic_rows_with_real_match"
        )
        if privacy.get("status") != "COMPLETED" or exact_matches is None:
            checks.append(PolicyCheckResult(
                criterion="no_exact_row_copies",
                component="privacy_risk",
                status="UNDETERMINED",
                actual_value=privacy.get("status", "UNKNOWN"),
                threshold=0,
                direction="must find no exact reference-row copies",
                reason="The exact-copy check did not complete, so this risk indicator could not be confirmed.",
            ))
        else:
            exact_matches = int(exact_matches)
            checks.append(PolicyCheckResult(
                criterion="no_exact_row_copies",
                component="privacy_risk",
                status="PASS" if exact_matches == 0 else "FAIL",
                actual_value=exact_matches,
                threshold=0,
                direction="must equal 0 exact copies",
                reason=(
                    "No exact reference-row copies were detected. This is an empirical risk indicator, not an anonymity guarantee."
                    if exact_matches == 0
                    else f"{exact_matches} generated row(s) exactly match a reference row."
                ),
            ))

    # 2. Robustness / constraint violation rate
    if resolved.max_constraint_violation_rate is not None:
        rob_status = robustness_details.get("status", "UNKNOWN")
        rate = (robustness_details.get("metrics") or {}).get("overall_violation_rate")
        if rob_status != "COMPLETED" or rate is None:
            checks.append(PolicyCheckResult(
                criterion="max_constraint_violation_rate",
                component="robustness_constraints",
                status="UNDETERMINED",
                actual_value=rate,
                threshold=resolved.max_constraint_violation_rate,
                direction="<= threshold",
                reason="Constraint violation rate was not available.",
            ))
        else:
            ok = float(rate) <= resolved.max_constraint_violation_rate
            checks.append(PolicyCheckResult(
                criterion="max_constraint_violation_rate",
                component="robustness_constraints",
                status="PASS" if ok else "FAIL",
                actual_value=float(rate),
                threshold=resolved.max_constraint_violation_rate,
                direction="<= threshold",
                reason=(
                    f"Violation rate {rate:.4f} within policy limit."
                    if ok else f"Violation rate {rate:.4f} exceeds limit {resolved.max_constraint_violation_rate}."
                ),
            ))

    # 3. Statistical TVD check (optional per-column bound)
    if resolved.max_tvd_per_column is not None:
        cols = (statistical_details.get("columns") or {})
        tvds = {
            name: col.get("total_variation_distance")
            for name, col in cols.items()
            if isinstance(col, dict) and col.get("type") == "categorical" and col.get("total_variation_distance") is not None
        }
        if statistical_details.get("status") not in {"COMPLETED", "INCOMPLETE"} or not tvds:
            checks.append(PolicyCheckResult(
                criterion="max_tvd_per_column",
                component="statistical_fidelity",
                status="SKIPPED",
                actual_value=None,
                threshold=resolved.max_tvd_per_column,
                reason="No categorical columns with TVD were available.",
            ))
        else:
            worst_col, worst_val = max(tvds.items(), key=lambda item: item[1])
            ok = float(worst_val) <= resolved.max_tvd_per_column
            checks.append(PolicyCheckResult(
                criterion="max_tvd_per_column",
                component="statistical_fidelity",
                status="PASS" if ok else "FAIL",
                actual_value=float(worst_val),
                threshold=resolved.max_tvd_per_column,
                direction="<= threshold",
                reason=(
                    f"Worst categorical TVD ({worst_col}={worst_val:.4f}) is within limit."
                    if ok else f"Column '{worst_col}' TVD ({worst_val:.4f}) exceeds limit {resolved.max_tvd_per_column}."
                ),
            ))

    # 4. Privacy indicator checks (policy heuristics — NOT formal privacy guarantees!)
    priv_status = privacy_details.get("status", "UNKNOWN")
    if resolved.max_exact_match_rate is not None:
        exact_rate = ((privacy_details.get("metrics") or {}).get("exact_match") or {}).get("synthetic_row_match_rate")
        if priv_status != "COMPLETED" or exact_rate is None:
            checks.append(PolicyCheckResult(
                criterion="max_exact_match_rate",
                component="privacy_risk",
                status="UNDETERMINED",
                actual_value=exact_rate,
                threshold=resolved.max_exact_match_rate,
                direction="<= threshold",
                reason="Exact-match privacy indicator did not complete.",
            ))
        else:
            ok = float(exact_rate) <= resolved.max_exact_match_rate
            checks.append(PolicyCheckResult(
                criterion="max_exact_match_rate",
                component="privacy_risk",
                status="PASS" if ok else "FAIL",
                actual_value=float(exact_rate),
                threshold=resolved.max_exact_match_rate,
                direction="<= threshold",
                reason=(
                    f"Exact-match rate {exact_rate:.4f} within policy indicator limit (not a formal privacy guarantee)."
                    if ok else f"Exact-match rate {exact_rate:.4f} exceeds limit {resolved.max_exact_match_rate}."
                ),
            ))

    if resolved.min_nn_distance_p05 is not None:
        p05 = (
            ((privacy_details.get("metrics") or {}).get("nearest_neighbor_distance") or {})
            .get("distance_quantiles", {})
            .get("0.05")
        )
        if priv_status != "COMPLETED" or p05 is None:
            checks.append(PolicyCheckResult(
                criterion="min_nn_distance_p05",
                component="privacy_risk",
                status="UNDETERMINED",
                actual_value=p05,
                threshold=resolved.min_nn_distance_p05,
                direction=">= threshold",
                reason="Nearest-neighbor distance quantile p05 was not available.",
            ))
        else:
            ok = float(p05) >= resolved.min_nn_distance_p05
            checks.append(PolicyCheckResult(
                criterion="min_nn_distance_p05",
                component="privacy_risk",
                status="PASS" if ok else "FAIL",
                actual_value=float(p05),
                threshold=resolved.min_nn_distance_p05,
                direction=">= threshold",
                reason=(
                    f"5th-percentile complete-record Gower distance {p05:.4f} meets policy indicator floor."
                    if ok else f"5th-percentile distance {p05:.4f} is below policy floor {resolved.min_nn_distance_p05}."
                ),
            ))

    # 5. ML utility checks
    if resolved.require_ml_utility:
        ml_status = ml_utility_details.get("status", "UNKNOWN")
        if evaluation_mode == EvaluationMode.PROMPT_SEED.value and resolved.require_strict_validation_for_ml:
            checks.append(PolicyCheckResult(
                criterion="independent_real_world_validation",
                component="ml_utility",
                status="UNDETERMINED",
                actual_value=evaluation_mode,
                threshold=EvaluationMode.STRICT_VALIDATION.value,
                reason=(
                    "Prompt-seed evaluation measures consistency with an LLM-generated seed, "
                    "not independent real-world strict validation; it cannot satisfy real-world ML benchmark acceptance."
                ),
            ))
        elif resolved.require_strict_validation_for_ml and (
            evaluation_mode != EvaluationMode.STRICT_VALIDATION.value or not holdout_isolated
        ):
            checks.append(PolicyCheckResult(
                criterion="strict_validation_holdout",
                component="ml_utility",
                status="UNDETERMINED",
                actual_value=evaluation_mode,
                threshold=EvaluationMode.STRICT_VALIDATION.value,
                reason="Policy requires strict_validation with holdout isolation for ML acceptance.",
            ))
        elif ml_status != "COMPLETED":
            checks.append(PolicyCheckResult(
                criterion="ml_utility_completed",
                component="ml_utility",
                status="UNDETERMINED",
                actual_value=ml_status,
                threshold="COMPLETED",
                reason=(
                    ml_utility_details.get("reason")
                    or f"ML utility evaluation is required by policy but status is {ml_status}."
                ),
            ))
        else:
            task = ml_utility_details.get("task")
            metrics = ml_utility_details.get("metrics") or {}
            trtr = metrics.get("TRTR") or {}
            tstr = metrics.get("TSTR") or {}
            if task == "classification" and resolved.max_trtr_tstr_f1_drop is not None:
                trtr_f1 = trtr.get("f1_weighted")
                tstr_f1 = tstr.get("f1_weighted")
                if trtr_f1 is None or tstr_f1 is None:
                    checks.append(PolicyCheckResult(
                        criterion="max_trtr_tstr_f1_drop",
                        component="ml_utility",
                        status="UNDETERMINED",
                        actual_value=None,
                        threshold=resolved.max_trtr_tstr_f1_drop,
                        reason="Weighted F1 metrics were unavailable.",
                    ))
                else:
                    drop = float(trtr_f1) - float(tstr_f1)
                    ok = drop <= resolved.max_trtr_tstr_f1_drop
                    checks.append(PolicyCheckResult(
                        criterion="max_trtr_tstr_f1_drop",
                        component="ml_utility",
                        status="PASS" if ok else "FAIL",
                        actual_value=drop,
                        threshold=resolved.max_trtr_tstr_f1_drop,
                        direction="<= threshold (TRTR - TSTR)",
                        reason=(
                            f"F1 drop ({drop:.4f}) is within policy tolerance."
                            if ok else f"F1 drop ({drop:.4f}) exceeds policy tolerance {resolved.max_trtr_tstr_f1_drop}."
                        ),
                    ))
            elif task == "regression" and resolved.max_trtr_tstr_r2_drop is not None:
                trtr_r2 = trtr.get("r2")
                tstr_r2 = tstr.get("r2")
                if trtr_r2 is None or tstr_r2 is None:
                    checks.append(PolicyCheckResult(
                        criterion="max_trtr_tstr_r2_drop",
                        component="ml_utility",
                        status="UNDETERMINED",
                        actual_value=None,
                        threshold=resolved.max_trtr_tstr_r2_drop,
                        reason="R² metrics were unavailable.",
                    ))
                else:
                    drop = float(trtr_r2) - float(tstr_r2)
                    ok = drop <= resolved.max_trtr_tstr_r2_drop
                    checks.append(PolicyCheckResult(
                        criterion="max_trtr_tstr_r2_drop",
                        component="ml_utility",
                        status="PASS" if ok else "FAIL",
                        actual_value=drop,
                        threshold=resolved.max_trtr_tstr_r2_drop,
                        direction="<= threshold (TRTR - TSTR)",
                        reason=(
                            f"R² drop ({drop:.4f}) is within policy tolerance."
                            if ok else f"R² drop ({drop:.4f}) exceeds policy tolerance {resolved.max_trtr_tstr_r2_drop}."
                        ),
                    ))

    # 6. Independent benchmark requirement (seed ML utility can NEVER satisfy this!)
    if resolved.require_independent_benchmark:
        bench = benchmark_evaluation_details or {}
        b_status = bench.get("status", "NOT_EVALUATED")
        b_origin = (bench.get("benchmark_provenance") or {}).get("origin")
        if b_status != "COMPLETED" or b_origin != "public_benchmark_registry":
            checks.append(PolicyCheckResult(
                criterion="independent_benchmark_completed",
                component="independent_benchmark",
                status="UNDETERMINED",
                actual_value=b_status,
                threshold="COMPLETED (public_benchmark_registry)",
                reason=(
                    bench.get("reason")
                    or "Policy requires independent public benchmark evidence; seed-based ML utility cannot satisfy it."
                ),
            ))
        else:
            b_task = bench.get("task")
            b_metrics = bench.get("metrics") or {}
            b_trtr = b_metrics.get("TRTR") or {}
            b_tstr = b_metrics.get("TSTR") or {}
            if b_task == "classification" and resolved.max_trtr_tstr_f1_drop is not None:
                tr_v, ts_v = b_trtr.get("f1_weighted"), b_tstr.get("f1_weighted")
                if tr_v is None or ts_v is None:
                    checks.append(PolicyCheckResult(
                        criterion="benchmark_max_trtr_tstr_f1_drop",
                        component="independent_benchmark",
                        status="UNDETERMINED",
                        actual_value=None,
                        threshold=resolved.max_trtr_tstr_f1_drop,
                        reason="Benchmark weighted F1 metrics were unavailable.",
                    ))
                else:
                    drop = float(tr_v) - float(ts_v)
                    ok = drop <= resolved.max_trtr_tstr_f1_drop
                    checks.append(PolicyCheckResult(
                        criterion="benchmark_max_trtr_tstr_f1_drop",
                        component="independent_benchmark",
                        status="PASS" if ok else "FAIL",
                        actual_value=drop,
                        threshold=resolved.max_trtr_tstr_f1_drop,
                        direction="<= threshold (TRTR - TSTR)",
                        reason=(
                            f"Benchmark F1 drop ({drop:.4f}) is within policy tolerance."
                            if ok else f"Benchmark F1 drop ({drop:.4f}) exceeds policy tolerance {resolved.max_trtr_tstr_f1_drop}."
                        ),
                    ))
            elif b_task == "regression" and resolved.max_trtr_tstr_r2_drop is not None:
                tr_v, ts_v = b_trtr.get("r2"), b_tstr.get("r2")
                if tr_v is None or ts_v is None:
                    checks.append(PolicyCheckResult(
                        criterion="benchmark_max_trtr_tstr_r2_drop",
                        component="independent_benchmark",
                        status="UNDETERMINED",
                        actual_value=None,
                        threshold=resolved.max_trtr_tstr_r2_drop,
                        reason="Benchmark R² metrics were unavailable.",
                    ))
                else:
                    drop = float(tr_v) - float(ts_v)
                    ok = drop <= resolved.max_trtr_tstr_r2_drop
                    checks.append(PolicyCheckResult(
                        criterion="benchmark_max_trtr_tstr_r2_drop",
                        component="independent_benchmark",
                        status="PASS" if ok else "FAIL",
                        actual_value=drop,
                        threshold=resolved.max_trtr_tstr_r2_drop,
                        direction="<= threshold (TRTR - TSTR)",
                        reason=(
                            f"Benchmark R² drop ({drop:.4f}) is within policy tolerance."
                            if ok else f"Benchmark R² drop ({drop:.4f}) exceeds policy tolerance {resolved.max_trtr_tstr_r2_drop}."
                        ),
                    ))

    statuses = {check.status for check in checks}
    reasons = [check.reason for check in checks if check.status in {"FAIL", "UNDETERMINED"}]

    if not checks:
        decision = AcceptanceStatus.UNDETERMINED
        accepted: Optional[bool] = None
        reasons = ["No applicable policy checks could be evaluated."]
        summary = "Acceptance undetermined: no checks applied."
    elif "FAIL" in statuses:
        decision = AcceptanceStatus.REJECTED
        accepted = False
        summary = f"Rejected under '{resolved.profile}' policy: {sum(c.status == 'FAIL' for c in checks)} check(s) failed."
    elif "UNDETERMINED" in statuses or evaluation_status == EvaluationStatus.INCOMPLETE.value:
        decision = AcceptanceStatus.UNDETERMINED
        accepted = None
        if evaluation_status == EvaluationStatus.INCOMPLETE.value:
            reasons.append("Overall evaluation status is INCOMPLETE; incomplete reports cannot be accepted.")
        summary = f"Undetermined under '{resolved.profile}' policy: required evidence is incomplete."
    else:
        decision = AcceptanceStatus.ACCEPTED
        accepted = True
        summary = f"Accepted under '{resolved.profile}' policy: all {len(checks)} evaluated check(s) passed."

    return AcceptanceDecision(
        status=decision,
        accepted=accepted,
        policy_profile=resolved.profile,
        policy_configured=True,
        evidence_category=evidence_category,
        checks=checks,
        reasons=reasons,
        summary=summary,
    )


def iteration_objective_key(report: Dict[str, Any]) -> Tuple[Any, ...]:
    """Deterministic lexicographic objective for selecting the best iteration.

    Higher tuple = better iteration. Avoids inventing a weighted scalar score:
      1. Acceptance status: ACCEPTED > REJECTED > UNDETERMINED
      2. Passed policy check count
      3. Negative failed policy check count (fewer failures better)
      4. Negative exact-match rate (fewer exact copies better)
      5. Negative schema issue count (fewer schema issues better)
      6. Negative constraint violation count
      7. Negative ML TRTR-TSTR gap (if available)
    """
    decision = report.get("acceptance_decision") or {}
    acc_rank = {
        AcceptanceStatus.ACCEPTED.value: 2,
        AcceptanceStatus.REJECTED.value: 1,
        AcceptanceStatus.UNDETERMINED.value: 0,
    }.get(report.get("acceptance_status", AcceptanceStatus.UNDETERMINED.value), 0)
    checks = decision.get("checks") or []
    pass_count = sum(1 for c in checks if c.get("status") == "PASS")
    fail_count = sum(1 for c in checks if c.get("status") == "FAIL")

    exact_rate = (
        ((report.get("privacy_details") or {}).get("metrics") or {})
        .get("exact_match", {})
        .get("synthetic_row_match_rate")
    )
    neg_exact = -float(exact_rate) if exact_rate is not None else -1.0

    schema_issues = len((report.get("schema_details") or {}).get("issues") or [])
    rob_violations = (
        ((report.get("robustness_details") or {}).get("metrics") or {})
        .get("total_violations")
    )
    neg_rob = -int(rob_violations) if rob_violations is not None else -10**9

    ml = report.get("ml_utility_details") or {}
    ml_gap = None
    if ml.get("status") == "COMPLETED":
        task = ml.get("task")
        metrics = ml.get("metrics") or {}
        if task == "classification":
            tr = (metrics.get("TRTR") or {}).get("f1_weighted")
            ts = (metrics.get("TSTR") or {}).get("f1_weighted")
            if tr is not None and ts is not None:
                ml_gap = float(tr) - float(ts)
        elif task == "regression":
            tr = (metrics.get("TRTR") or {}).get("r2")
            ts = (metrics.get("TSTR") or {}).get("r2")
            if tr is not None and ts is not None:
                ml_gap = float(tr) - float(ts)
    neg_ml_gap = -ml_gap if ml_gap is not None else -10**9

    return (
        acc_rank,
        pass_count,
        -fail_count,
        neg_exact,
        -schema_issues,
        neg_rob,
        neg_ml_gap,
    )


def summarize_iteration_objective(report: Dict[str, Any]) -> Dict[str, Any]:
    """Human-readable summary of the key fields used by iteration_objective_key."""
    decision = report.get("acceptance_decision") or {}
    checks = decision.get("checks") or []
    exact_rate = (
        ((report.get("privacy_details") or {}).get("metrics") or {})
        .get("exact_match", {})
        .get("synthetic_row_match_rate")
    )
    return {
        "acceptance_status": report.get("acceptance_status"),
        "policy_checks_passed": sum(1 for c in checks if c.get("status") == "PASS"),
        "policy_checks_failed": sum(1 for c in checks if c.get("status") == "FAIL"),
        "exact_match_rate": exact_rate,
        "schema_issue_count": len((report.get("schema_details") or {}).get("issues") or []),
        "constraint_violations": ((report.get("robustness_details") or {}).get("metrics") or {}).get("total_violations"),
    }


def determine_release_status(
    *,
    generation_status: str,
    evaluation_status: Optional[str],
    acceptance_status: Optional[str],
    policy_configured: Optional[bool],
    artifact_available: bool = True,
) -> Tuple[str, bool, str]:
    """Single source of truth for artifact release-gate eligibility.

    Only artifacts that completed generation AND completed evaluation AND
    were explicitly ACCEPTED under a configured policy are APPROVED_FOR_RELEASE.
    """
    gen = str(generation_status or "").lower()
    if gen != "completed" or not artifact_available:
        return (
            ReleaseStatus.NOT_READY.value,
            False,
            "Generated artifact is not ready for release.",
        )

    ev = str(evaluation_status or "UNKNOWN").upper()
    acc = str(acceptance_status or "UNDETERMINED").upper()

    if ev in {"PENDING", "RUNNING", "UNKNOWN", "SKIPPED"}:
        return (
            ReleaseStatus.NOT_EVALUATED.value,
            False,
            f"Evaluation status is {ev}; artifact is not approved for release.",
        )
    if ev == "FAILED":
        return (
            ReleaseStatus.BLOCKED_UNDETERMINED.value if policy_configured else ReleaseStatus.NOT_EVALUATED.value,
            False,
            "Evaluation failed; artifact cannot be approved for automatic release.",
        )
    if policy_configured is not True:
        return (
            ReleaseStatus.UNAPPROVED_NO_POLICY.value,
            False,
            "No quality requirements were configured for this assessment; artifact is not quality-approved.",
        )
    if ev == "COMPLETED" and acc == AcceptanceStatus.ACCEPTED.value:
        return (
            ReleaseStatus.APPROVED_FOR_RELEASE.value,
            True,
            "Artifact passed all required checks under the configured acceptance policy.",
        )
    if acc == AcceptanceStatus.REJECTED.value:
        return (
            ReleaseStatus.BLOCKED_REJECTED.value,
            False,
            "Artifact was REJECTED by the configured acceptance policy and is blocked from automatic release.",
        )
    return (
        ReleaseStatus.BLOCKED_UNDETERMINED.value,
        False,
        "Artifact acceptance is UNDETERMINED (incomplete or missing required evidence) and is blocked from automatic release.",
    )
