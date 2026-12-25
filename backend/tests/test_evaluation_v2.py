"""Comprehensive v2 evaluation engine tests (privacy, leakage, policy, pipeline, quality, robustness)."""

import json
import os
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app.agents.evaluation_agent import EvaluationAgent
from app.agents.optimization_agent import OptimizationAgent
from app.graph import nodes
from app.graph.routers import should_optimize
from app.schemas.dataset import truncate_json_data
from app.schemas.evaluation import AcceptanceStatus, EvaluationReport, EvaluationStatus
from app.tools.acceptance_policy import automatic_policy_for_context, evaluate_acceptance_policy, iteration_objective_key
from app.tools.data_quality_evaluator import evaluate_data_quality
from app.tools.ml_utility_evaluator import evaluate_ml_utility
from app.tools.privacy_checker import evaluate_privacy_risk
from app.tools.provenance import compute_schema_fingerprint, split_reference_for_strict_validation
from app.tools.robustness_evaluator import evaluate_robustness_constraints
from app.tools.statistical_evaluator import evaluate_statistical_quality
from app.workers import graph_worker


# ── Privacy: Complete-record Gower nearest-neighbor regression tests ──────────

def test_privacy_nearest_neighbor_does_not_mix_features_across_different_rows():
    """Regression test for B1: matching col A on row 0 and col B on row 1 MUST NOT yield distance 0."""
    reference = pd.DataFrame({
        "a": [0.0, 10.0],
        "b": [10.0, 0.0],
    })
    synthetic = pd.DataFrame({
        "a": [0.0],
        "b": [0.0],
    })
    result = evaluate_privacy_risk(reference, synthetic)
    nn = result["metrics"]["nearest_neighbor_distance"]
    # True complete-record Gower distance:
    #   vs row 0: (|0-0|/10 + |0-10|/10) / 2 = 0.5
    #   vs row 1: (|0-10|/10 + |0-0|/10) / 2 = 0.5
    # Old buggy implementation returned 0.0!
    assert nn["distance_quantiles"]["0.0"] == pytest.approx(0.5)
    assert nn["distance_quantiles"]["0.5"] == pytest.approx(0.5)
    assert nn["distance_quantiles"]["1.0"] == pytest.approx(0.5)


def test_privacy_mixed_data_complete_record_distance_and_histogram():
    reference = pd.DataFrame({
        "num": [0.0, 100.0],
        "cat": ["x", "y"],
        "flag": [True, False],
    })
    synthetic = pd.DataFrame({
        "num": [0.0, 50.0],
        "cat": ["y", "x"],
        "flag": [False, True],
    })
    result = evaluate_privacy_risk(reference, synthetic)
    nn = result["metrics"]["nearest_neighbor_distance"]
    # row 0 [0, y, False]: vs [0, x, True] = (0 + 1 + 1)/3 = 2/3; vs [100, y, False] = (1 + 0 + 0)/3 = 1/3 -> min = 1/3
    # row 1 [50, x, True]: vs [0, x, True] = (0.5 + 0 + 0)/3 = 1/6; vs [100, y, False] = (0.5 + 1 + 1)/3 = 2.5/3 -> min = 1/6
    assert nn["distance_quantiles"]["0.0"] == pytest.approx(1 / 6)
    assert nn["distance_quantiles"]["1.0"] == pytest.approx(1 / 3)
    assert len(nn["histogram"]) == 10
    assert sum(bin_item["count"] for bin_item in nn["histogram"]) == 2
    assert result["formal_privacy_guarantees"] is None
    assert result["assessment_type"] == "empirical_indicators"


def test_privacy_rare_record_exposure_and_attribute_disclosure():
    reference = pd.DataFrame({
        "zip": ["10001", "10001", "10002", "99999"],
        "age": [30, 30, 40, 88],
        "secret": ["low", "low", "med", "rare_diag"],
    })
    synthetic = pd.DataFrame({
        "zip": ["10001", "99999"],
        "age": [30, 88],
        "secret": ["low", "rare_diag"],
    })
    result = evaluate_privacy_risk(
        reference,
        synthetic,
        rare_record_max_count=1,
        quasi_identifiers=["zip", "age"],
        sensitive_attributes=["secret"],
    )
    rare = result["metrics"]["rare_record_exposure"]
    assert rare["rare_reference_records_matched_exactly"] >= 1
    attr = result["metrics"]["attribute_disclosure"]
    assert attr["status"] == "COMPLETED"
    assert attr["exact_sensitive_prediction_accuracy_on_matched"] == pytest.approx(1.0)
    assert attr["lift_over_majority_baseline"] > 0


# ── Strict Validation Holdout Isolation Regression Test ───────────────────────

def test_strict_validation_never_exposes_holdout_rows_to_generator_fit(tmp_path, monkeypatch):
    """Regression test for B2: generator.fit() must ONLY receive training rows, never holdout rows."""
    rng = np.random.default_rng(123)
    n = 100
    reference = pd.DataFrame({
        "row_id": np.arange(n),
        "signal": rng.normal(size=n),
        "group": [f"g{i % 3}" for i in range(n)],
        "label": [i % 2 for i in range(n)],
    })
    ref_path = tmp_path / "reference.csv"
    reference.to_csv(ref_path, index=False)

    captured_fit_ids = []

    class RecordingGenerator:
        def __init__(self, parameters=None):
            self.parameters = parameters or {}
            self.effective_parameters = {}
            self.random_seed_applied = True

        def fit(self, df):
            captured_fit_ids.extend(df["row_id"].tolist())

        def generate(self, num_rows, random_seed=None):
            # Return a realistic synthetic slice derived strictly from training IDs
            return reference[reference["row_id"].isin(captured_fit_ids)].sample(
                n=num_rows, replace=True, random_state=random_seed or 42
            ).reset_index(drop=True)

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", RecordingGenerator)

    state = {
        "real_data_path": str(ref_path),
        "evaluation_mode": "strict_validation",
        "evaluation_config": {
            "evaluation_mode": "strict_validation",
            "target_column": "label",
            "task_type": "classification",
            "test_size": 0.25,
            "random_seed": 7,
            "acceptance_policy": "ml_development",
        },
        "generation_plan": {"selected_model": "GaussianCopula", "parameters": {}, "random_seed": 7},
        "profile_json": {"summary": {"row_count": 75}},
        "iteration": 0,
        "max_iterations": 1,
    }

    state = nodes.prepare_evaluation_split_node(state)
    holdout_df = pd.read_csv(state["holdout_data_path"])
    holdout_ids = set(holdout_df["row_id"].tolist())
    assert len(holdout_ids) == 25

    state = nodes.generate_data_node(state)
    assert captured_fit_ids, "generator.fit was never called"
    assert set(captured_fit_ids).isdisjoint(holdout_ids), "HOLDOUT LEAKAGE DETECTED!"

    state = nodes.evaluate_data_node(state)
    report = state["evaluation_report"]
    assert report["evaluation_mode"] == "strict_validation"
    assert report["provenance"]["holdout_isolated"] is True
    assert report["ml_utility_details"]["holdout_isolated"] is True
    assert report["generator_metadata"]["fit_source_role"] if "generator_metadata" in report else True
    assert state["generator_metadata"]["holdout_isolated_during_fit"] is True

    # Cleanup temp files created during test
    for key in ("train_data_path", "holdout_data_path", "synthetic_data_path"):
        path = state.get(key)
        if path and os.path.exists(path):
            os.remove(path)


# ── Data Quality & Robustness & Statistical Datetime ──────────────────────────

def test_data_quality_evaluator_reports_duplicates_missingness_invalid_and_rare_categories():
    ref = pd.DataFrame({
        "num": [1.0, 2.0, 3.0, np.nan, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
        "cat": ["common"] * 9 + ["rare_one"],
    })
    synth = pd.DataFrame({
        "num": [1.0, 1.0, np.inf, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0],
        "cat": ["common"] * 10,
    })
    res = evaluate_data_quality(ref, synth)
    assert res["status"] == "COMPLETED"
    assert res["metrics"]["invalid_values"]["total_invalid_or_non_finite_numeric"] == 1
    assert res["metrics"]["rare_category_preservation"]["cat"]["preservation_rate"] == 0.0
    assert 0.0 <= res["metrics"]["missingness"]["missingness_pattern_similarity"] <= 1.0


def test_robustness_constraints_detects_explicit_and_reference_violations():
    ref = pd.DataFrame({"age": [20, 30, 40], "status": ["active", "inactive", "active"]})
    synth = pd.DataFrame({"age": [15, 25, 50], "status": ["active", "banned", None]})
    res = evaluate_robustness_constraints(
        ref,
        synth,
        constraints={
            "age": {"min": 18, "max": 45},
            "status": {"allowed_values": ["active", "inactive"], "nullable": False},
        },
    )
    assert res["status"] == "COMPLETED"
    assert res["metrics"]["total_violations"] == 4  # age: 15 & 50; status: banned & None
    assert res["metrics"]["failed_constraints"] == 3


def test_statistical_evaluator_supports_datetime_columns_in_days():
    ref = pd.DataFrame({"ts": pd.to_datetime(["2025-01-01", "2025-01-03", "2025-01-05"])})
    synth = pd.DataFrame({"ts": pd.to_datetime(["2025-01-02", "2025-01-04", "2025-01-06"])})
    res = evaluate_statistical_quality(ref, synth)
    assert res["columns"]["ts"]["type"] == "datetime"
    assert res["columns"]["ts"]["wasserstein_distance_days"] == pytest.approx(1.0)
    assert res["columns"]["ts"]["median_difference_days"] == pytest.approx(1.0)


# ── ML Utility: PR-AUC, Multi-Seed, Disabled/Skipped, Contradiction Fixed ────

def test_ml_utility_binary_pr_auc_multi_seed_and_no_stale_roc_contradiction():
    rng = np.random.default_rng(99)
    n = 120
    x = rng.normal(size=n)
    frame = pd.DataFrame({"x": x, "y": (x > 0).astype(int)})
    result = evaluate_ml_utility(
        frame,
        frame.copy(),
        target_column="y",
        task_type="classification",
        random_seeds=[11, 22, 33],
        match_training_size=True,
    )
    assert result["status"] == "COMPLETED"
    assert result["metrics"]["pr_auc"]["TRTR"]["status"] == "COMPLETED"
    assert result["metrics"]["pr_auc"]["TSTR"]["status"] == "COMPLETED"
    assert result["multi_seed_summary"]["TSTR"]["f1_weighted"]["count"] == 3
    assert "ROC-AUC is reported unavailable in this implementation" not in " ".join(result["limitations"])


def test_ml_utility_skipped_when_disabled():
    frame = pd.DataFrame({"x": [1, 2, 3], "y": [0, 1, 0]})
    result = evaluate_ml_utility(frame, frame, enabled=False)
    assert result["status"] == "SKIPPED"


# ── Acceptance Policy & Optimization Loop ─────────────────────────────────────

def test_acceptance_policy_explicit_outcomes_and_incomplete_never_accepted():
    valid_schema = {"status": "COMPLETED", "valid": True, "issues": [], "missing_columns": [], "columns": []}
    good_priv = {
        "status": "COMPLETED",
        "metrics": {
            "exact_match": {"synthetic_row_match_rate": 0.0},
            "nearest_neighbor_distance": {"distance_quantiles": {"0.05": 0.25}},
        },
    }
    good_rob = {"status": "COMPLETED", "metrics": {"overall_violation_rate": 0.0, "total_violations": 0}}

    accepted = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="standard_reference",
        schema_details=valid_schema,
        statistical_details={"status": "COMPLETED", "columns": {}},
        privacy_details=good_priv,
        ml_utility_details={"status": "SKIPPED"},
        robustness_details=good_rob,
        policy="privacy_sensitive",
    )
    assert accepted.status == AcceptanceStatus.ACCEPTED
    assert accepted.accepted is True

    incomplete = evaluate_acceptance_policy(
        evaluation_status="INCOMPLETE",
        evaluation_mode="standard_reference",
        schema_details=valid_schema,
        statistical_details={"status": "INCOMPLETE", "columns": {}},
        privacy_details=good_priv,
        ml_utility_details={"status": "INCOMPLETE"},
        robustness_details=good_rob,
        policy="privacy_sensitive",
    )
    assert incomplete.status == AcceptanceStatus.UNDETERMINED
    assert incomplete.accepted is None

    rejected = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="standard_reference",
        schema_details=valid_schema,
        statistical_details={"status": "COMPLETED", "columns": {}},
        privacy_details={
            "status": "COMPLETED",
            "metrics": {
                "exact_match": {"synthetic_row_match_rate": 0.5},
                "nearest_neighbor_distance": {"distance_quantiles": {"0.05": 0.0}},
            },
        },
        ml_utility_details={"status": "SKIPPED"},
        robustness_details=good_rob,
        policy="privacy_sensitive",
    )
    assert rejected.status == AcceptanceStatus.REJECTED
    assert rejected.accepted is False


def test_system_automatic_assessment_checks_structure_without_universal_metric_limits():
    decision = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="standard_reference",
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        data_quality_details={"status": "COMPLETED", "metrics": {"invalid_values": {"total_invalid_or_non_finite_numeric": 0}}},
        statistical_details={"status": "COMPLETED", "columns": {}},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_rows_with_real_match": 0}}},
        ml_utility_details={"status": "SKIPPED", "reason": "No prediction target was identified."},
        robustness_details={"status": "COMPLETED", "metrics": {"total_constraints_checked": 0}},
        policy="automatic",
    )
    assert decision.status == AcceptanceStatus.ACCEPTED
    assert decision.policy_configured is True
    assert {check.criterion for check in decision.checks} == {
        "schema_valid", "no_missing_columns", "no_incompatible_types", "valid_generated_values", "no_exact_row_copies"
    }
    assert all(check.status == "PASS" for check in decision.checks)
    # No distribution or ML score cutoff is silently invented.
    assert not {"max_tvd_per_column", "max_trtr_tstr_f1_drop"} & {
        check.criterion for check in decision.checks
    }


def test_automatic_assessment_does_not_pass_unavailable_or_failed_required_structure():
    skipped = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="standard_reference",
        schema_details={"status": "SKIPPED"},
        data_quality_details={"status": "SKIPPED", "metrics": {}},
        statistical_details={"status": "SKIPPED"},
        privacy_details={"status": "SKIPPED"},
        ml_utility_details={"status": "SKIPPED"},
        robustness_details={"status": "SKIPPED"},
        policy="automatic",
    )
    assert skipped.status == AcceptanceStatus.UNDETERMINED
    assert skipped.accepted is None
    assert all(check.status != "PASS" for check in skipped.checks)

    invalid = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="standard_reference",
        schema_details={"status": "COMPLETED", "valid": False, "issues": ["missing field"], "missing_columns": ["city"], "columns": []},
        data_quality_details={"status": "COMPLETED", "metrics": {"invalid_values": {"total_invalid_or_non_finite_numeric": 0}}},
        statistical_details={"status": "COMPLETED", "columns": {}},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_rows_with_real_match": 0}}},
        ml_utility_details={"status": "SKIPPED"},
        robustness_details={"status": "COMPLETED", "metrics": {"total_constraints_checked": 0}},
        policy="automatic",
    )
    assert invalid.status == AcceptanceStatus.REJECTED
    assert invalid.accepted is False

    copied_rows = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="standard_reference",
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        data_quality_details={"status": "COMPLETED", "metrics": {"invalid_values": {"total_invalid_or_non_finite_numeric": 2}}},
        statistical_details={"status": "COMPLETED", "columns": {}},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_rows_with_real_match": 1}}},
        ml_utility_details={"status": "SKIPPED"},
        robustness_details={"status": "COMPLETED", "metrics": {"total_constraints_checked": 0}},
        policy="automatic",
    )
    assert copied_rows.status == AcceptanceStatus.REJECTED
    assert copied_rows.accepted is False
    assert {check.criterion for check in copied_rows.checks if check.status == "FAIL"} == {
        "valid_generated_values", "no_exact_row_copies"
    }


def test_no_manual_policy_is_not_approved_and_incomplete_evaluation_stays_incomplete():
    inputs = {
        "evaluation_mode": "standard_reference",
        "schema_details": {"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        "data_quality_details": {"status": "COMPLETED", "metrics": {"invalid_values": {"total_invalid_or_non_finite_numeric": 0}}},
        "statistical_details": {"status": "COMPLETED", "columns": {}},
        "privacy_details": {"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_rows_with_real_match": 0}}},
        "ml_utility_details": {"status": "SKIPPED"},
        "robustness_details": {"status": "COMPLETED", "metrics": {}},
    }
    no_policy = evaluate_acceptance_policy(evaluation_status="COMPLETED", policy="none", **inputs)
    assert no_policy.policy_configured is False
    assert no_policy.status == AcceptanceStatus.UNDETERMINED
    assert no_policy.accepted is None

    incomplete = evaluate_acceptance_policy(evaluation_status="INCOMPLETE", policy="automatic", **inputs)
    assert incomplete.status == AcceptanceStatus.UNDETERMINED
    assert incomplete.accepted is None


def test_automatic_ml_requirements_only_apply_with_inferred_use_and_valid_target():
    no_target = automatic_policy_for_context(
        "automatic", intended_task="ml_benchmark", target_column=None, task_type=None
    )
    assert no_target == "automatic"

    ml_policy = automatic_policy_for_context(
        "automatic", intended_task="ml_benchmark", target_column="label", task_type="classification"
    )
    assert ml_policy["profile"] == "automatic"
    assert ml_policy["require_ml_utility"] is True
    assert ml_policy["require_strict_validation_for_ml"] is True
    assert ml_policy["max_trtr_tstr_f1_drop"] == 0.15

    prompt_seed = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="prompt_seed",
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        data_quality_details={"status": "COMPLETED", "metrics": {"invalid_values": {"total_invalid_or_non_finite_numeric": 0}}},
        statistical_details={"status": "COMPLETED"},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_rows_with_real_match": 0}}},
        ml_utility_details={"status": "COMPLETED", "task": "classification", "metrics": {"TRTR": {"f1_weighted": 0.9}, "TSTR": {"f1_weighted": 0.9}}},
        robustness_details={"status": "COMPLETED", "metrics": {"total_constraints_checked": 0}},
        policy=ml_policy,
        holdout_isolated=True,
    )
    assert prompt_seed.status == AcceptanceStatus.UNDETERMINED
    assert prompt_seed.accepted is None
    assert any(check.criterion == "evidence_category_allowed" and check.status == "UNDETERMINED" for check in prompt_seed.checks)


def test_router_only_optimizes_completed_rejected_within_budget():
    assert should_optimize({"evaluation_status": "COMPLETED", "acceptance_status": "REJECTED", "iteration": 1, "max_iterations": 3}) == "optimize"
    assert should_optimize({"evaluation_status": "COMPLETED", "acceptance_status": "ACCEPTED", "iteration": 1, "max_iterations": 3}) == "end"
    assert should_optimize({"evaluation_status": "COMPLETED", "acceptance_status": "UNDETERMINED", "iteration": 1, "max_iterations": 3}) == "end"
    assert should_optimize({"evaluation_status": "INCOMPLETE", "acceptance_status": "REJECTED", "iteration": 1, "max_iterations": 3}) == "end"
    assert should_optimize({"evaluation_status": "FAILED", "acceptance_status": "REJECTED", "iteration": 1, "max_iterations": 3}) == "end"
    assert should_optimize({"evaluation_status": "COMPLETED", "acceptance_status": "REJECTED", "iteration": 3, "max_iterations": 3}) == "end"


def test_optimization_agent_error_stops_explicitly_instead_of_switching_model(monkeypatch):
    agent = object.__new__(OptimizationAgent)

    class FailingLLM:
        def invoke(self, _messages):
            raise RuntimeError("LLM timeout")

    agent.llm = FailingLLM()
    plan = agent.optimize({"selected_model": "CTGAN", "parameters": {"epochs": 10}}, {}, iteration=1, max_iterations=3)
    assert plan.action == "fail"
    assert plan.new_model == "CTGAN"


def test_evaluation_agent_handles_none_legacy_scores_without_type_error():
    agent = object.__new__(EvaluationAgent)

    class FailingLLM:
        def invoke(self, _messages):
            raise RuntimeError("offline")

    agent.llm = FailingLLM()
    report = EvaluationReport(evaluation_status=EvaluationStatus.COMPLETED, overall_score=None, passed=None)
    summary = agent.summarize_evaluation(report)
    assert "COMPLETED" in summary
    assert "UNDETERMINED" in summary


def test_truncate_json_data_fallback_returns_valid_dict():
    big = {f"key_{i}": "x" * 100 for i in range(50)}
    result = truncate_json_data(big, 200, "test")
    assert isinstance(result, dict)
    assert result["_truncated"] is True
    json.dumps(result)


def test_best_iteration_objective_prefers_accepted_and_fewer_exact_matches():
    rejected_copy = {
        "acceptance_status": "REJECTED",
        "acceptance_decision": {"checks": [{"status": "FAIL"}]},
        "privacy_details": {"metrics": {"exact_match": {"synthetic_row_match_rate": 0.5}}},
        "schema_details": {"issues": []},
        "robustness_details": {"metrics": {"total_violations": 0}},
    }
    accepted_clean = {
        "acceptance_status": "ACCEPTED",
        "acceptance_decision": {"checks": [{"status": "PASS"}]},
        "privacy_details": {"metrics": {"exact_match": {"synthetic_row_match_rate": 0.0}}},
        "schema_details": {"issues": []},
        "robustness_details": {"metrics": {"total_violations": 0}},
    }
    assert iteration_objective_key(accepted_clean) > iteration_objective_key(rejected_copy)


def test_schema_fingerprint_is_deterministic_and_sensitive_to_changes():
    a = pd.DataFrame({"x": [1, 2], "y": ["a", "b"]})
    b = pd.DataFrame({"x": [3, 4], "y": ["c", "d"]})
    c = pd.DataFrame({"x": ["one", "two"], "y": ["a", "b"]})
    assert compute_schema_fingerprint(a) == compute_schema_fingerprint(b)
    assert compute_schema_fingerprint(a) != compute_schema_fingerprint(c)


def test_split_reference_for_strict_validation_produces_disjoint_partitions():
    df = pd.DataFrame({"x": np.arange(40), "label": np.arange(40) % 2})
    train_df, holdout_df, meta = split_reference_for_strict_validation(
        df, test_size=0.25, random_seed=42, target_column="label", task_type="classification"
    )
    assert meta["split_performed_before_training"] is True
    assert len(train_df) == 30
    assert len(holdout_df) == 10
    assert set(train_df["x"]).isdisjoint(set(holdout_df["x"]))
