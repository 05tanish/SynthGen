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
    req = PromptGenerationRequest(prompt="Sales dataset", row_count=10000, seed_row_count=1000, evaluation_mode="prompt_seed")
    assert req.evaluation_mode == "prompt_seed"
    assert req.row_count == 10000
    assert req.seed_row_count == 1000
    with pytest.raises(ValueError):
        PromptGenerationRequest(prompt="Sales dataset", row_count=50, evaluation_mode="invalid_mode")


# ── Structured 1,000-row Seed Generator (Mocked LLM, Zero External Calls) ────

def test_structured_seed_generator_produces_1000_rows_with_relationships():
    import io
    import json
    from types import SimpleNamespace
    from app.agents.seed_generator_agent import SeedGeneratorAgent

    fake_spec = {
        "dataset_topic": "customer churn",
        "target_column": "churned",
        "task_type": "classification",
        "columns": [
            {"name": "age", "data_type": "integer", "min": 18, "max": 75, "mean": 42, "std": 12},
            {"name": "spend", "data_type": "float", "min": 10, "max": 2000, "mean": 400, "std": 200},
            {"name": "plan", "data_type": "categorical", "categories": ["free", "pro", "ent"], "weights": [0.5, 0.35, 0.15]},
            {"name": "churned", "data_type": "categorical", "categories": ["0", "1"], "weights": [0.6, 0.4]},
        ],
        "relationships": [
            {"target": "churned", "drivers": [{"column": "spend", "weight": 1.2}, {"column": "age", "weight": -0.5}], "noise_std": 0.4}
        ],
    }

    class FakeLLM:
        def invoke(self, _messages):
            return SimpleNamespace(content=json.dumps(fake_spec))

    agent = SeedGeneratorAgent(llm=FakeLLM())
    csv_text, meta = agent.generate_seed_dataset("Customer churn dataset", random_seed=42)
    df = pd.read_csv(io.StringIO(csv_text))
    assert meta["requested_seed_rows"] == 1000
    assert meta["actual_seed_rows"] == 1000
    assert len(df) == 1000
    assert meta["spec_source"] == "llm_structured_spec"
    assert meta["detected_target_column"] == "churned"
    assert meta["detected_task_type"] == "classification"
    assert meta["applied_relationship_count"] == 1
    assert set(df["churned"].astype(str).unique()) == {"0", "1"}


def test_structured_seed_generator_fallback_when_llm_fails():
    import io
    from app.agents.seed_generator_agent import SeedGeneratorAgent

    class BrokenLLM:
        def invoke(self, _messages):
            raise RuntimeError("rate limited")

    agent = SeedGeneratorAgent(llm=BrokenLLM())
    csv_text, meta = agent.generate_seed_dataset("Predict loan approval churn", target_rows=120, random_seed=9)
    df = pd.read_csv(io.StringIO(csv_text))
    assert len(df) == 120
    assert meta["spec_source"] == "fallback_spec"
    assert meta["actual_seed_rows"] == 120
    assert meta["detected_task_type"] == "classification"


# ── Evaluation-Mode Bypass Prevention ─────────────────────────────────────────

@pytest.mark.parametrize("attempted_mode", ["standard_reference", "strict_validation"])
def test_prompt_seed_provenance_cannot_bypass_presplit_or_erase_disclaimer(tmp_path, monkeypatch, attempted_mode):
    seed_df = _cls_seed(n=60, seed=12)
    seed_path = tmp_path / "seed_nobypass.csv"
    seed_df.to_csv(seed_path, index=False)

    fit_ids = []

    class GuardGen(_RecordingStub):
        def fit(self, df):
            fit_ids.extend(df["row_id"].tolist())
            super().fit(df)

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", GuardGen)
    wf = build_workflow()
    state = wf.invoke({
        "dataset_id": 202,
        "reference_dataset_id": 202,
        "synthetic_dataset_id": "job-202-synth",
        "generation_job_id": 202,
        "real_data_path": str(seed_path),
        "evaluation_mode": attempted_mode,
        "requested_evaluation_mode": attempted_mode,
        "evaluation_config": {
            "evaluation_mode": attempted_mode,
            "target_column": "label",
            "task_type": "classification",
            "test_size": 0.25,
            "random_seed": 12,
        },
        "provenance_metadata": {
            "dataset_role": "reference",
            "origin": "prompt_seed",
            "provenance_declaration": "llm_generated_seed",
            "requested_seed_rows": 60,
            "actual_seed_rows": 60,
            "requested_synthetic_rows": 500,
        },
        "iteration": 0,
        "max_iterations": 1,
    })

    holdout_ids = set(pd.read_csv(state["holdout_data_path"])["row_id"].tolist())
    assert state["evaluation_mode"] == "prompt_seed"
    assert state["holdout_isolated"] is True
    assert set(fit_ids).isdisjoint(holdout_ids)
    report = state["evaluation_report"]
    assert report["evidence_category"] == "B_PROMPT_SEED_STRICT"
    assert report["evaluation_protocol"] == "strict_pre_split"
    assert report["provenance"]["reference_source"] == "llm_generated_seed"
    assert report["provenance"]["requested_seed_rows"] == 60
    assert report["provenance"]["actual_seed_rows"] == 60
    assert report["ml_utility_details"]["provenance_notice"] == PROMPT_SEED_DISCLAIMER

    for k in ("prepared_train_data_path", "train_data_path", "holdout_data_path", "synthetic_data_path"):
        if state.get(k) and os.path.exists(state[k]):
            os.remove(state[k])


# ── Task-Aware Eligibility Reason Codes & Target Leakage Heuristics ──────────

def test_task_aware_eligibility_reason_codes():
    df_small_cls = pd.DataFrame({
        "x": np.arange(30),
        "y": [0] * 28 + [1] * 2,  # min class count = 2 < 3
    })
    res = evaluate_ml_utility(
        df_small_cls, df_small_cls,
        target_column="y", task_type="classification",
        prompt_seed_mode=True, min_samples_per_class=3,
    )
    assert res["status"] == "NOT_EVALUATED"
    assert res["reason_code"] == "too_few_samples_per_class"

    df_ok = _cls_seed(30)
    res_ho = evaluate_ml_utility(
        df_ok.iloc[:27], df_ok.iloc[:27],
        target_column="label", task_type="classification",
        real_train_data=df_ok.iloc[:27], real_test_data=df_ok.iloc[27:],
        holdout_isolated=True, prompt_seed_mode=True, min_holdout_rows=5,
    )
    assert res_ho["status"] == "NOT_EVALUATED"
    assert res_ho["reason_code"] == "insufficient_holdout_rows"


def test_target_leakage_heuristics_detect_duplicate_derived_and_correlated():
    from app.tools.ml_utility_evaluator import detect_target_leakage_heuristics

    rng = np.random.default_rng(3)
    y = rng.normal(50, 10, 40)
    df = pd.DataFrame({
        "target": y,
        "target_copy": y,
        "target_proxy": y + rng.normal(0, 0.01, 40),
        "noise": rng.normal(0, 1, 40),
    })
    findings = detect_target_leakage_heuristics(df, "target", "regression")
    checks = {f["check"] for f in findings}
    assert "duplicate_of_target_heuristic" in checks
    assert "derived_name_heuristic" in checks
    assert "high_correlation_heuristic" in checks


# ── Training-Size Fairness Matching ──────────────────────────────────────────

def test_match_training_size_equalizes_tstr_to_trtr_and_reports_original():
    df = _cls_seed(60, seed=5)
    train_df = df.iloc[:45].reset_index(drop=True)
    holdout_df = df.iloc[45:].reset_index(drop=True)
    big_synth = train_df.sample(n=400, replace=True, random_state=5).reset_index(drop=True)

    res = evaluate_ml_utility(
        train_df, big_synth,
        target_column="label", task_type="classification",
        real_train_data=train_df, real_test_data=holdout_df,
        holdout_isolated=True, match_training_size=True,
        prompt_seed_mode=True, random_seed=5,
    )
    assert res["status"] == "COMPLETED"
    assert res["dataset_sizes"]["training_size_matched"] is True
    assert res["dataset_sizes"]["original_synthetic_training_rows"] == 400
    assert res["dataset_sizes"]["synthetic_training_rows"] == 45


# ── Four-Category Evidence Classification & Policy ───────────────────────────

def test_four_evidence_categories_and_policy_profiles():
    from app.tools.acceptance_policy import classify_evidence_category

    assert classify_evidence_category(evaluation_mode="strict_validation", holdout_isolated=True, origin="user_upload") == "A_UPLOADED_STRICT"
    assert classify_evidence_category(evaluation_mode="prompt_seed", holdout_isolated=True, origin="prompt_seed") == "B_PROMPT_SEED_STRICT"
    assert classify_evidence_category(evaluation_mode="standard_reference", holdout_isolated=False, origin="user_upload") == "C_STANDARD_REFERENCE"
    assert classify_evidence_category(evaluation_mode="strict_validation", holdout_isolated=True, origin="public_benchmark_registry") == "D_INDEPENDENT_BENCHMARK"

    # prompt_seed_consistency accepts B_PROMPT_SEED_STRICT explicitly as seed-only evidence
    dec = evaluate_acceptance_policy(
        evaluation_status="COMPLETED",
        evaluation_mode="prompt_seed",
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        statistical_details={"status": "COMPLETED"},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_row_match_rate": 0.0}}},
        ml_utility_details={"status": "COMPLETED", "task": "classification", "metrics": {"TRTR": {"f1_weighted": 0.85}, "TSTR": {"f1_weighted": 0.78}}},
        robustness_details={"status": "COMPLETED", "metrics": {"overall_violation_rate": 0.0}},
        policy="prompt_seed_consistency",
        holdout_isolated=True,
        origin="prompt_seed",
    )
    assert dec.evidence_category == "B_PROMPT_SEED_STRICT"
    assert dec.status == AcceptanceStatus.ACCEPTED
    assert dec.accepted is True
