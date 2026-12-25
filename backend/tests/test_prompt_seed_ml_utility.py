"""Comprehensive tests for prompt-based ML Utility (Seed TRTR vs Seed TSTR).

Covers every requirement in Section 9: classification, regression, missing/constant/
imbalanced/null target, insufficient size, missing synthetic target, strict holdout
isolation (generator & preprocessing never see holdout rows), identical holdout
comparison, reproducibility, fail-closed split without downgrade, acceptance policy,
and API provenance defaults.
"""

import os
import numpy as np
import pandas as pd
import pytest

from app.api.routes.datasets import PromptGenerationRequest
from app.graph import nodes
from app.graph.workflow import build_workflow
from app.schemas.evaluation import AcceptanceStatus, EvaluationMode
from app.tools.acceptance_policy import evaluate_acceptance_policy
from app.tools.ml_utility_evaluator import PROMPT_SEED_DISCLAIMER, evaluate_ml_utility


def _cls_seed(n: int = 80, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    x1 = rng.normal(0, 1, n)
    x2 = rng.choice(["a", "b", "c"], n)
    logit = 1.4 * x1 + np.where(x2 == "a", 0.5, -0.3)
    y = (rng.random(n) < 1 / (1 + np.exp(-logit))).astype(int)
    return pd.DataFrame({"row_id": np.arange(n), "x1": x1, "x2": x2, "label": y})


def _reg_seed(n: int = 80, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    x1 = rng.normal(0, 2, n)
    x2 = rng.normal(5, 1, n)
    y = 2.5 * x1 - x2 + rng.normal(0, 0.3, n)
    return pd.DataFrame({"row_id": np.arange(n), "x1": x1, "x2": x2, "price": y})


class _RecordingStub:
    def __init__(self, parameters=None):
        self.parameters = parameters or {}
        self.effective_parameters = {}
        self.random_seed_applied = True
        self._fit_df = None

    def fit(self, df):
        self._fit_df = df.copy(deep=True)

    def generate(self, num_rows, random_seed=None):
        return self._fit_df.sample(n=num_rows, replace=True, random_state=random_seed or 42).reset_index(drop=True)


# ── 1 & 2. Valid Classification & Regression via Full Prompt Workflow ─────────

def test_prompt_seed_classification_full_workflow_and_leakage_isolation(tmp_path, monkeypatch):
    seed_df = _cls_seed(n=80, seed=42)
    seed_path = tmp_path / "llm_seed.csv"
    seed_df.to_csv(seed_path, index=False)

    captured = {"fit_ids": [], "prep_ids": []}

    class LeakGuardGen(_RecordingStub):
        def fit(self, fit_df):
            captured["fit_ids"].extend(fit_df["row_id"].tolist())
            super().fit(fit_df)

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", LeakGuardGen)

    wf = build_workflow()
    state = wf.invoke({
        "dataset_id": 101,
        "reference_dataset_id": 101,
        "synthetic_dataset_id": "job-101-synth",
        "generation_job_id": 101,
        "real_data_path": str(seed_path),
        "evaluation_mode": "prompt_seed",
        "requested_evaluation_mode": "prompt_seed",
        "evaluation_config": {
            "evaluation_mode": "prompt_seed",
            "target_column": "label",
            "task_type": "classification",
            "test_size": 0.25,
            "random_seed": 42,
        },
        "provenance_metadata": {
            "dataset_role": "reference",
            "origin": "prompt_seed",
            "provenance_declaration": "llm_generated_seed",
            "authenticity_status": "llm_generated_reference",
        },
        "iteration": 0,
        "max_iterations": 1,
    })

    holdout_df = pd.read_csv(state["holdout_data_path"])
    prep_train_df = pd.read_csv(state["prepared_train_data_path"])
    holdout_ids = set(holdout_df["row_id"].tolist())

    # Neither generator NOR preparation ever sees holdout rows.
    assert set(captured["fit_ids"]).isdisjoint(holdout_ids)
    assert set(prep_train_df["row_id"].tolist()).isdisjoint(holdout_ids)
    assert len(holdout_ids) == 20
    assert state["preparation_manifest"]["fit_scope"] == "seed_training_split_only"
    assert state["generator_metadata"]["fit_source_role"] == "seed_training_split"

    report = state["evaluation_report"]
    assert report["evaluation_mode"] == "prompt_seed"
    assert report["provenance"]["reference_source"] == "llm_generated_seed"
    assert report["provenance"]["generator_training_source"] == "seed_training_split"

    ml = report["ml_utility_details"]
    assert ml["status"] == "COMPLETED"
    assert ml["evaluation_mode"] == "prompt_seed"
    assert ml["reference_source"] == "llm_generated_seed"
    assert ml["generator_training_source"] == "seed_training_split"
    assert ml["holdout_isolated"] is True
    assert ml["train_size"] == 60
    assert ml["holdout_size"] == 20
    assert ml["random_seed"] == 42
    assert ml["provenance_notice"] == PROMPT_SEED_DISCLAIMER
    assert {"accuracy", "precision_weighted", "recall_weighted", "f1_weighted"}.issubset(ml["metrics"]["TRTR"])
    assert {"accuracy", "precision_weighted", "recall_weighted", "f1_weighted"}.issubset(ml["metrics"]["TSTR"])
    assert "f1_weighted" in ml["metric_differences"]
    assert ml["metric_differences"]["f1_weighted"]["delta_tstr_minus_trtr"] == pytest.approx(
        ml["metrics"]["TSTR"]["f1_weighted"] - ml["metrics"]["TRTR"]["f1_weighted"]
    )

    for k in ("prepared_train_data_path", "train_data_path", "holdout_data_path", "synthetic_data_path"):
        if state.get(k) and os.path.exists(state[k]):
            os.remove(state[k])


def test_prompt_seed_regression_and_reproducibility():
    df = _reg_seed(n=60, seed=7)
    train_df = df.iloc[:45].reset_index(drop=True)
    holdout_df = df.iloc[45:].reset_index(drop=True)
    synth_df = train_df.sample(n=45, replace=True, random_state=7).reset_index(drop=True)

    r1 = evaluate_ml_utility(
        train_df, synth_df,
        target_column="price", task_type="regression",
        real_train_data=train_df, real_test_data=holdout_df,
        holdout_isolated=True, random_seed=42, prompt_seed_mode=True,
    )
    r2 = evaluate_ml_utility(
        train_df, synth_df,
        target_column="price", task_type="regression",
        real_train_data=train_df, real_test_data=holdout_df,
        holdout_isolated=True, random_seed=42, prompt_seed_mode=True,
    )
    assert r1["status"] == "COMPLETED"
    assert r1["metrics"] == r2["metrics"]
    assert {"mae", "rmse", "r2"}.issubset(r1["metrics"]["TRTR"])
    assert {"mae", "rmse", "r2"}.issubset(r1["metrics"]["TSTR"])
    assert r1["metric_differences"]["mae"]["direction"] == "lower_is_better"
    assert r1["metric_differences"]["r2"]["direction"] == "higher_is_better"


# ── 3–8. Edge & Unsuitable Target Validation Cases (NOT_EVALUATED) ────────────

def test_prompt_seed_missing_target_returns_not_evaluated():
    df = _cls_seed(30)
    res = evaluate_ml_utility(df, df, target_column=None, task_type="classification", prompt_seed_mode=True)
    assert res["status"] == "NOT_EVALUATED"
    assert res["errors"] == []
    assert "no target" in res["reason"].lower()
    assert res["provenance_notice"] == PROMPT_SEED_DISCLAIMER


def test_prompt_seed_constant_target_returns_not_evaluated():
    df = pd.DataFrame({"x": np.arange(20), "y": ["same"] * 20})
    res = evaluate_ml_utility(df, df, target_column="y", task_type="classification", prompt_seed_mode=True)
    assert res["status"] == "NOT_EVALUATED"
    assert "constant" in res["reason"].lower()


def test_prompt_seed_imbalanced_target_emits_warning():
    rng = np.random.default_rng(1)
    y = [0] * 54 + [1] * 6  # 9:1 imbalance
    df = pd.DataFrame({"x": rng.normal(0, 1, 60), "y": y})
    res = evaluate_ml_utility(df, df, target_column="y", task_type="classification", prompt_seed_mode=True)
    assert any("imbalanced" in w.lower() for w in res["warnings"])


def test_prompt_seed_insufficient_size_returns_not_evaluated():
    df = pd.DataFrame({"x": [1, 2, 3], "y": [0, 1, 0]})
    res = evaluate_ml_utility(df, df, target_column="y", task_type="classification", prompt_seed_mode=True)
    assert res["status"] == "NOT_EVALUATED"
    assert "at least 5" in res["reason"].lower()


def test_prompt_seed_missing_target_values_warns_and_handles_cleanly():
    df = _cls_seed(40)
    df.loc[:5, "label"] = np.nan
    res = evaluate_ml_utility(df, df, target_column="label", task_type="classification", prompt_seed_mode=True)
    assert res["status"] == "COMPLETED"
    assert any("missing value" in w.lower() for w in res["warnings"])


def test_prompt_seed_synthetic_missing_target_returns_not_evaluated():
    df = _cls_seed(40)
    synth_missing = df.drop(columns=["label"])
    res = evaluate_ml_utility(df, synth_missing, target_column="label", task_type="classification", prompt_seed_mode=True)
    assert res["status"] == "NOT_EVALUATED"
    assert "both datasets" in res["reason"].lower()


# ── 14. Failed Split Fails Closed Without Falling Back ────────────────────────

def test_prompt_seed_failed_split_does_not_fallback_to_standard_reference(tmp_path):
    tiny_seed = pd.DataFrame({"x": [1, 2, 3, 4], "y": [0, 1, 0, 1]})
    seed_path = tmp_path / "tiny_seed.csv"
    tiny_seed.to_csv(seed_path, index=False)

    state = nodes.prepare_evaluation_split_node({
        "real_data_path": str(seed_path),
        "evaluation_mode": "prompt_seed",
        "requested_evaluation_mode": "prompt_seed",
        "provenance_metadata": {"origin": "prompt_seed"},
        "evaluation_config": {"evaluation_mode": "prompt_seed", "target_column": "y", "task_type": "classification"},
    })
    assert state["evaluation_mode"] == "prompt_seed"
    assert state["strict_split_failed"] is True
    assert state["holdout_isolated"] is False


# ── Acceptance Policy Does Not Conflate prompt_seed With Real Benchmark ───────

def test_acceptance_policy_does_not_accept_prompt_seed_as_real_ml_benchmark():
    dec = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode=EvaluationMode.PROMPT_SEED.value,
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        statistical_details={"status": "COMPLETED"},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_row_match_rate": 0.0}}},
        ml_utility_details={"status": "COMPLETED", "task": "classification", "metrics": {"TRTR": {"f1_weighted": 0.9}, "TSTR": {"f1_weighted": 0.85}}},
        robustness_details={"status": "COMPLETED", "metrics": {"overall_violation_rate": 0.0}},
        policy="ml_development",
        holdout_isolated=True,
    )
    assert dec.status == AcceptanceStatus.UNDETERMINED
    assert dec.accepted is None
    assert any("llm-generated seed" in r.lower() for r in dec.reasons)


def test_acceptance_policy_does_not_pass_not_evaluated_ml_utility():
    dec = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode=EvaluationMode.STANDARD_REFERENCE.value,
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        statistical_details={"status": "COMPLETED"},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_row_match_rate": 0.0}}},
        ml_utility_details={"status": "NOT_EVALUATED", "reason": "No target column configured."},
        robustness_details={"status": "COMPLETED", "metrics": {"overall_violation_rate": 0.0}},
        policy={"profile": "custom", "require_ml_utility": True, "require_strict_validation_for_ml": False},
        holdout_isolated=False,
    )
    assert dec.status == AcceptanceStatus.UNDETERMINED
    assert dec.accepted is None
    assert any("no target column" in r.lower() for r in dec.reasons)


def test_prompt_generation_request_accepts_prompt_seed_mode():
    req = PromptGenerationRequest(prompt="Sales dataset", row_count=50, evaluation_mode="prompt_seed")
    assert req.evaluation_mode == "prompt_seed"
    with pytest.raises(ValueError):
        PromptGenerationRequest(prompt="Sales dataset", row_count=50, evaluation_mode="invalid_mode")
