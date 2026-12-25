"""Deterministic tests for optional independent public benchmark ML utility in prompt-based generation.

Zero live network calls, zero paid LLM calls. Uses local fixtures and monkeypatching.
"""

import os

import numpy as np
import pandas as pd
import pytest

from app.api.routes.datasets import PromptGenerationRequest
from app.graph import nodes
from app.graph.workflow import build_workflow
from app.schemas.evaluation import AcceptanceStatus
from app.tools import benchmark_evaluator
from app.tools.acceptance_policy import evaluate_acceptance_policy
from app.tools.benchmark_evaluator import BENCHMARK_EVAL_DISCLAIMER, evaluate_against_independent_benchmark


def _diabetes_like(n: int = 120, seed: int = 42, *, rename: bool = False) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    glucose = rng.normal(120, 30, n)
    bmi = rng.normal(30, 6, n)
    age = rng.integers(21, 70, n).astype(float)
    logit = 0.04 * (glucose - 120) + 0.08 * (bmi - 30) + 0.02 * (age - 40)
    outcome = np.where(rng.random(n) < 1 / (1 + np.exp(-logit)), "tested_positive", "tested_negative")
    cols = {
        ("gluc" if rename else "glucose"): glucose,
        ("body_mass" if rename else "bmi"): bmi,
        ("years" if rename else "age"): age,
        ("diabetes_flag" if rename else "class"): outcome,
    }
    return pd.DataFrame(cols)


def _wine_like(n: int = 120, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    alcohol = rng.normal(10.5, 1.0, n)
    acidity = rng.normal(0.5, 0.15, n)
    quality = np.round(5.5 + 0.8 * (alcohol - 10.5) - 2.0 * (acidity - 0.5) + rng.normal(0, 0.3, n), 1)
    return pd.DataFrame({"alcohol": alcohol, "volatile_acidity": acidity, "quality": quality})


class _StubGen:
    def __init__(self, parameters=None):
        self.parameters = parameters or {}
        self.effective_parameters = {}
        self.random_seed_applied = True
        self._fit_df = None

    def fit(self, df):
        self._fit_df = df.copy(deep=True)

    def generate(self, num_rows, random_seed=None):
        return self._fit_df.sample(n=num_rows, replace=True, random_state=random_seed or 42).reset_index(drop=True)


# 1. Compatible benchmark classification + explicit mapping + artifact immutability
def test_benchmark_evaluation_with_explicit_mapping_does_not_mutate_synthetic():
    bench_df = _diabetes_like(120, seed=1)
    synth_df = _diabetes_like(250, seed=2, rename=True)
    orig_cols = list(synth_df.columns)

    mapping = {
        "glucose": "gluc",
        "bmi": "body_mass",
        "age": "years",
        "class": "diabetes_flag",
    }
    res = evaluate_against_independent_benchmark(
        synth_df,
        benchmark_id="openml_diabetes",
        benchmark_target_column="class",
        benchmark_feature_mapping=mapping,
        expected_task_type="classification",
        expected_target_name="diabetes_flag",
        match_training_size=True,
        random_seed=42,
        benchmark_df=bench_df,
        benchmark_meta={"file_sha256": "abc123", "download_timestamp": "2026-12-25T00:00:00Z"},
    )
    assert list(synth_df.columns) == orig_cols  # never mutated!
    assert res["status"] == "COMPLETED"
    assert res["evidence_category"] == "D_INDEPENDENT_BENCHMARK"
    assert res["benchmark_provenance"]["origin"] == "public_benchmark_registry"
    assert res["benchmark_provenance"]["file_sha256"] == "abc123"
    assert res["dataset_sizes"]["training_size_matched"] is True
    assert res["dataset_sizes"]["original_synthetic_training_rows"] == 250
    assert res["dataset_sizes"]["synthetic_training_rows"] == res["train_size"]
    assert res["provenance_notice"] == BENCHMARK_EVAL_DISCLAIMER


# 2. Regression benchmark works cleanly
def test_benchmark_evaluation_regression():
    bench_df = _wine_like(120, seed=7)
    synth_df = _wine_like(120, seed=8)
    res = evaluate_against_independent_benchmark(
        synth_df,
        benchmark_id="uci_wine_quality_red",
        benchmark_target_column="quality",
        expected_task_type="regression",
        expected_target_name="quality",
        benchmark_df=bench_df,
    )
    assert res["status"] == "COMPLETED"
    assert res["task"] == "regression"
    assert {"mae", "rmse", "r2"}.issubset(res["metrics"]["TRTR"])
    assert {"mae", "rmse", "r2"}.issubset(res["metrics"]["TSTR"])


# 3–6. Compatibility fail-closed cases -> NOT_EVALUATED
def test_incompatible_task_target_missing_features_and_types_return_not_evaluated():
    bench_df = _diabetes_like(100)
    synth_df = _diabetes_like(100)

    # Task mismatch
    r_task = evaluate_against_independent_benchmark(
        synth_df, benchmark_id="openml_diabetes", expected_task_type="regression", benchmark_df=bench_df
    )
    assert r_task["status"] == "NOT_EVALUATED"
    assert r_task["reason_code"] == "incompatible_task_type"

    # Unrelated target semantics without explicit mapping
    r_sem = evaluate_against_independent_benchmark(
        synth_df,
        benchmark_id="openml_diabetes",
        expected_task_type="classification",
        expected_target_name="subscription_churn",
        benchmark_df=bench_df,
    )
    assert r_sem["status"] == "NOT_EVALUATED"
    assert r_sem["reason_code"] == "incompatible_target_semantics"

    # Missing required feature
    r_miss = evaluate_against_independent_benchmark(
        synth_df.drop(columns=["bmi"]),
        benchmark_id="openml_diabetes",
        benchmark_df=bench_df,
    )
    assert r_miss["status"] == "NOT_EVALUATED"
    assert r_miss["reason_code"] == "missing_required_features"

    # Type mismatch
    bad_type = synth_df.copy()
    bad_type["glucose"] = "not_a_number"
    r_type = evaluate_against_independent_benchmark(
        bad_type, benchmark_id="openml_diabetes", benchmark_df=bench_df
    )
    assert r_type["status"] == "NOT_EVALUATED"
    assert r_type["reason_code"] == "incompatible_feature_types"


# 7. Small / imbalanced benchmark returns NOT_EVALUATED
def test_small_or_imbalanced_benchmark_returns_not_evaluated():
    tiny = _diabetes_like(12)
    r_small = evaluate_against_independent_benchmark(tiny, benchmark_id="openml_diabetes", benchmark_df=tiny)
    assert r_small["status"] == "NOT_EVALUATED"
    assert r_small["reason_code"] in {"insufficient_seed_rows", "insufficient_holdout_rows", "too_few_samples_per_class"}


# 8. Temporal split holds out latest timestamps untouched
def test_temporal_benchmark_split_is_ordered():
    df = _diabetes_like(80)
    df["event_date"] = pd.date_range("2025-01-01", periods=80, freq="D").astype(str)
    tr, te, meta = benchmark_evaluator._split_temporal_benchmark(df, "event_date", 0.25)
    assert meta["split_scheme"] == "temporal_ordered_train_test"
    assert tr["event_date"].max() < te["event_date"].min()
    assert len(tr) == 60 and len(te) == 20


# 9. Full prompt workflow: benchmark NEVER enters SDV fit(), results kept strictly separate
def test_full_prompt_workflow_keeps_benchmark_isolated_from_sdv_and_separate_in_report(tmp_path, monkeypatch):
    seed_df = _diabetes_like(100, seed=11)
    seed_df["seed_marker"] = np.arange(100)
    bench_df = _diabetes_like(120, seed=99)
    bench_df["glucose"] = bench_df["glucose"] + 1000.0  # unmistakable offset!

    seed_path = tmp_path / "seed.csv"
    seed_df.to_csv(seed_path, index=False)

    captured_fit_means = []

    class SpyGen(_StubGen):
        def fit(self, df):
            captured_fit_means.append(float(df["glucose"].mean()))
            super().fit(df)

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", SpyGen)
    monkeypatch.setattr(
        benchmark_evaluator,
        "acquire_benchmark_dataset",
        lambda _bid: (bench_df.copy(), b"csv", {"file_sha256": "deadbeef", "download_timestamp": "2026-12-25T00:00:00Z"}),
    )

    wf = build_workflow()
    state = wf.invoke({
        "dataset_id": 500,
        "reference_dataset_id": 500,
        "synthetic_dataset_id": "job-500-synth",
        "generation_job_id": 500,
        "real_data_path": str(seed_path),
        "evaluation_mode": "prompt_seed",
        "requested_evaluation_mode": "prompt_seed",
        "evaluation_config": {
            "evaluation_mode": "prompt_seed",
            "target_column": "class",
            "task_type": "classification",
            "test_size": 0.2,
            "random_seed": 42,
            "match_training_size": True,
            "independent_benchmark": {
                "enabled": True,
                "benchmark_id": "openml_diabetes",
                "benchmark_target_column": "class",
                "benchmark_feature_mapping": {},
            },
        },
        "provenance_metadata": {
            "dataset_role": "reference",
            "origin": "prompt_seed",
            "provenance_declaration": "llm_generated_seed",
        },
        "iteration": 0,
        "max_iterations": 1,
    })

    # SDV trained strictly on seed mean (~120), NEVER benchmark mean (~1120)!
    assert captured_fit_means and captured_fit_means[0] < 300.0

    report = state["evaluation_report"]
    # Seed ML Utility and Independent Benchmark ML Utility remain completely separate!
    assert report["ml_utility_details"]["evaluation_mode"] == "prompt_seed"
    assert report["evidence_category"] == "B_PROMPT_SEED_STRICT"
    bench_rep = report["benchmark_evaluation_details"]
    assert bench_rep["status"] == "COMPLETED"
    assert bench_rep["evidence_category"] == "D_INDEPENDENT_BENCHMARK"
    assert bench_rep["benchmark_provenance"]["file_sha256"] == "deadbeef"

    for k in ("prepared_train_data_path", "train_data_path", "holdout_data_path", "synthetic_data_path"):
        if state.get(k) and os.path.exists(state[k]):
            os.remove(state[k])


# 10. Acceptance policy: seed-only CANNOT satisfy independent_benchmark_required
def test_acceptance_policy_requires_real_benchmark_evidence():
    # Seed completed, NO benchmark -> UNDETERMINED
    d_missing = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="prompt_seed",
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        statistical_details={"status": "COMPLETED"},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_row_match_rate": 0.0}}},
        ml_utility_details={"status": "COMPLETED", "task": "classification", "metrics": {"TRTR": {"f1_weighted": 0.9}, "TSTR": {"f1_weighted": 0.9}}},
        benchmark_evaluation_details={},
        robustness_details={"status": "COMPLETED", "metrics": {"overall_violation_rate": 0.0}},
        policy="independent_benchmark_required",
        holdout_isolated=True,
        origin="prompt_seed",
    )
    assert d_missing.status == AcceptanceStatus.UNDETERMINED
    assert d_missing.accepted is None

    # Completed eligible benchmark from public_benchmark_registry -> ACCEPTED
    d_ok = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="prompt_seed",
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        statistical_details={"status": "COMPLETED"},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_row_match_rate": 0.0}}},
        ml_utility_details={"status": "COMPLETED"},
        benchmark_evaluation_details={
            "status": "COMPLETED",
            "task": "classification",
            "benchmark_provenance": {"origin": "public_benchmark_registry"},
            "metrics": {"TRTR": {"f1_weighted": 0.80}, "TSTR": {"f1_weighted": 0.72}},
        },
        robustness_details={"status": "COMPLETED", "metrics": {"overall_violation_rate": 0.0}},
        policy="independent_benchmark_required",
        holdout_isolated=True,
        origin="prompt_seed",
    )
    assert d_ok.status == AcceptanceStatus.ACCEPTED
    assert d_ok.accepted is True


def test_prompt_generation_request_optional_benchmark_fields():
    # Backward compatible without benchmark
    req_plain = PromptGenerationRequest(prompt="Simple table", row_count=100)
    assert req_plain.benchmark_evaluation_enabled is False
    assert req_plain.benchmark_id is None

    # With optional benchmark fields
    req_bench = PromptGenerationRequest(
        prompt="Diabetes table",
        row_count=500,
        benchmark_evaluation_enabled=True,
        benchmark_id="openml_diabetes",
        benchmark_target_column="class",
        benchmark_feature_mapping={"glucose": "gluc"},
    )
    assert req_bench.benchmark_id == "openml_diabetes"
