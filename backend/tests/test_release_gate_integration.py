"""End-to-end integration tests for the integrated intelligence, strict validation,
provenance, acceptance policy, and mandatory backend release gate.
"""

import hashlib
import os
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_current_user
from app.api.routes import jobs as jobs_routes
from app.api.routes import datasets as datasets_routes
from app.db.database import get_db
from app.graph import nodes
from app.graph.workflow import build_workflow
from app.main import app
from app.models.dataset import Dataset
from app.models.job import Job, JobStatus
from app.models.user import User
from app.schemas.evaluation import AcceptanceStatus, EvaluationMode, EvaluationStatus, ReleaseStatus
from app.tools.acceptance_policy import determine_release_status, evaluate_acceptance_policy


def _make_mixed_df(n: int = 80, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return pd.DataFrame({
        "age": rng.integers(18, 70, size=n).astype(float),
        "income": rng.normal(50000, 12000, size=n).round(2),
        "segment": rng.choice(["A", "B", "C"], size=n, p=[0.5, 0.35, 0.15]),
        "target": rng.integers(0, 2, size=n),
    })


class _StubGenerator:
    """Deterministic generator stub that samples from the exact fit DataFrame."""

    def __init__(self, parameters=None):
        self.parameters = parameters or {}
        self.effective_parameters = dict(parameters or {})
        self.random_seed_applied = True
        self._fit_df = None

    def fit(self, df):
        self._fit_df = df.copy(deep=True)

    def generate(self, num_rows, random_seed=None):
        return self._fit_df.sample(n=num_rows, replace=True, random_state=random_seed or 42).reset_index(drop=True)


# ── 1. Full Integrated LangGraph Workflow (Upload + Strict Validation) ────────

def test_full_workflow_runs_intelligence_split_prep_gen_eval_and_release_gate(tmp_path, monkeypatch):
    df = _make_mixed_df(n=100, seed=11)
    ref_path = tmp_path / "uploaded_ref.csv"
    df.to_csv(ref_path, index=False)
    original_sha = hashlib.sha256(ref_path.read_bytes()).hexdigest()

    captured = {"fit_rows": 0, "fit_ages": None}

    class RecordingStub(_StubGenerator):
        def fit(self, fit_df):
            captured["fit_rows"] = len(fit_df)
            captured["fit_ages"] = fit_df["income"].tolist()
            super().fit(fit_df)

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", RecordingStub)

    workflow = build_workflow()
    initial_state = {
        "dataset_id": 10,
        "reference_dataset_id": 10,
        "synthetic_dataset_id": "job-10-synthetic",
        "generation_job_id": 10,
        "reference_sha256": original_sha,
        "real_data_path": str(ref_path),
        "requirement": "Generate 80 rows preserving age and income",
        "requirement_analysis": {"required_columns": ["age", "income", "nonexistent_col"]},
        "evaluation_mode": "strict_validation",
        "requested_evaluation_mode": "strict_validation",
        "evaluation_config": {
            "evaluation_mode": "strict_validation",
            "target_column": "target",
            "task_type": "classification",
            "test_size": 0.25,
            "random_seed": 11,
            "acceptance_policy": "schema_conformance",
            "intended_task": "synthetic_generation",
        },
        "provenance_metadata": {
            "dataset_role": "reference",
            "origin": "user_upload",
            "provenance_declaration": "internal_test",
        },
        "iteration": 0,
        "max_iterations": 1,
        "is_successful": False,
        "status_message": "start",
    }

    final_state = workflow.invoke(initial_state)

    # Original uploaded file MUST remain byte-identical.
    assert hashlib.sha256(ref_path.read_bytes()).hexdigest() == original_sha

    # Intelligence, qualification, compatibility, and preparation MUST all have executed.
    assert final_state["intelligence_profile"]["summary"]["row_count"] == 100
    assert final_state["qualification_result"]["qualification_status"] in {"READY", "CONDITIONALLY_READY"}
    assert isinstance(final_state["generator_compatibility"], list)
    assert final_state["preparation_manifest"]["original_mutated"] is False
    assert final_state["preparation_manifest"]["fit_scope"] == "training_partition_only"
    assert final_state["preparation_manifest"]["holdout_touched"] is False

    # Generator fitted strictly on training partition (75 rows), never full 100.
    assert captured["fit_rows"] == 75
    assert final_state["generator_metadata"]["holdout_isolated_during_fit"] is True
    assert final_state["generator_metadata"]["fit_source_role"] == "prepared_training_partition"

    # Prompt vs uploaded schema conflict recorded explicitly (uploaded ref retained!).
    assert final_state["prompt_schema_conflicts"]
    assert any("nonexistent_col" in msg for msg in final_state["prompt_schema_conflicts"])

    # Report persists all integrated sections + release gate status.
    report = final_state["evaluation_report"]
    assert report["evaluation_mode"] == EvaluationMode.STRICT_VALIDATION.value
    assert report["requested_evaluation_mode"] == EvaluationMode.STRICT_VALIDATION.value
    assert report["strict_split_failed"] is False
    assert report["dataset_intelligence"]["qualification"]["qualification_status"] in {"READY", "CONDITIONALLY_READY"}
    assert report["preparation_manifest"]["preparation_mode"] == "standard_non_destructive"
    assert report["evaluation_status"] == EvaluationStatus.COMPLETED.value
    assert report["acceptance_status"] == AcceptanceStatus.ACCEPTED.value
    assert report["release_status"] == ReleaseStatus.APPROVED_FOR_RELEASE.value
    assert report["eligible_for_release"] is True

    # Clean up temp artifacts
    for key in ("prepared_train_data_path", "train_data_path", "holdout_data_path", "synthetic_data_path"):
        p = final_state.get(key)
        if p and os.path.exists(p):
            os.remove(p)


# ── 2. UNSUITABLE Dataset Blocks Generation ───────────────────────────────────

def test_unsuitable_constant_dataset_is_blocked_before_generator_fit(tmp_path, monkeypatch):
    df = pd.DataFrame({"a": [1, 1, 1, 1, 1, 1, 1, 1, 1, 1], "b": ["x"] * 10})
    ref_path = tmp_path / "constant.csv"
    df.to_csv(ref_path, index=False)

    fit_called = {"flag": False}

    class GuardStub(_StubGenerator):
        def fit(self, fit_df):
            fit_called["flag"] = True

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", GuardStub)

    workflow = build_workflow()
    final_state = workflow.invoke({
        "dataset_id": 20,
        "real_data_path": str(ref_path),
        "evaluation_mode": "standard_reference",
        "evaluation_config": {"evaluation_mode": "standard_reference"},
        "iteration": 0,
        "max_iterations": 1,
    })

    assert final_state["qualification_result"]["qualification_status"] == "UNSUITABLE"
    assert fit_called["flag"] is False
    assert final_state.get("synthetic_data_path") is None


# ── 3. Strict Validation Fail-Closed (No Silent Downgrade!) ───────────────────

def test_strict_validation_fails_closed_without_falling_back_to_standard_reference(tmp_path, monkeypatch):
    # Tiny 4-row dataset cannot perform valid strict split (< 5 rows).
    df = pd.DataFrame({"x": [1, 2, 3, 4], "y": [0, 1, 0, 1]})
    ref_path = tmp_path / "tiny.csv"
    df.to_csv(ref_path, index=False)

    fit_called = {"flag": False}

    class FailIfCalled(_StubGenerator):
        def fit(self, fit_df):
            fit_called["flag"] = True

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", FailIfCalled)

    state = {
        "real_data_path": str(ref_path),
        "evaluation_mode": "strict_validation",
        "requested_evaluation_mode": "strict_validation",
        "evaluation_config": {
            "evaluation_mode": "strict_validation",
            "target_column": "y",
            "task_type": "classification",
            "acceptance_policy": "ml_development",
        },
        "generation_plan": {"selected_model": "GaussianCopula", "parameters": {}, "random_seed": 42},
        "iteration": 0,
        "max_iterations": 1,
    }

    state = nodes.prepare_evaluation_split_node(state)
    # MUST NOT silently switch to standard_reference!
    assert state["evaluation_mode"] == "strict_validation"
    assert state["requested_evaluation_mode"] == "strict_validation"
    assert state["strict_split_failed"] is True
    assert state["holdout_isolated"] is False

    # generate_data_node MUST refuse to fit full reference data.
    state = nodes.generate_data_node(state)
    assert fit_called["flag"] is False
    assert "failed closed" in state["status_message"].lower()

    # evaluate_data_node (even if given an artifact directly) MUST fail closed.
    synth_path = tmp_path / "synth.csv"
    df.to_csv(synth_path, index=False)
    state["synthetic_data_path"] = str(synth_path)
    state = nodes.evaluate_data_node(state)
    report = state["evaluation_report"]
    assert report["evaluation_mode"] == "strict_validation"
    assert report["strict_split_failed"] is True
    assert report["ml_utility_details"]["status"] == "FAILED"
    assert report["acceptance_status"] != AcceptanceStatus.ACCEPTED.value
    assert report["eligible_for_release"] is False


def test_acceptance_policy_rejects_when_require_strict_validation_not_met():
    decision = evaluate_acceptance_policy(
        evaluation_status=EvaluationStatus.COMPLETED.value,
        evaluation_mode=EvaluationMode.STANDARD_REFERENCE.value,
        schema_details={"status": "COMPLETED", "valid": True, "missing_columns": [], "columns": []},
        statistical_details={"status": "COMPLETED"},
        privacy_details={"status": "COMPLETED", "metrics": {"exact_match": {"synthetic_row_match_rate": 0.0}}},
        ml_utility_details={"status": "COMPLETED"},
        robustness_details={"status": "COMPLETED", "metrics": {"overall_violation_rate": 0.0}},
        policy={"profile": "custom", "require_strict_validation": True},
        holdout_isolated=False,
    )
    assert decision.status == AcceptanceStatus.REJECTED
    assert decision.accepted is False
    assert any("strict_validation" in r for r in decision.reasons)


# ── 4. Robustness Preparation Preserves Imperfect Data ────────────────────────

def test_robustness_preparation_preserves_missing_duplicates_and_outliers(tmp_path):
    df = pd.DataFrame({
        "num": [1.0, 2.0, 2.0, 1000.0, np.nan, 3.0, 4.0, 5.0, 6.0, 7.0],
        "cat": ["a", "b", "b", "rare", "a", None, "a", "b", "a", "b"],
    })
    ref_path = tmp_path / "imperfect.csv"
    df.to_csv(ref_path, index=False)

    state = nodes.prepare_data_node({
        "real_data_path": str(ref_path),
        "evaluation_mode": "standard_reference",
        "intended_task": "robustness_test",
        "preparation_config": {"missing_strategy": "drop_rows", "duplicate_strategy": "drop_exact", "cap_outliers_iqr": True},
        "qualification_result": {"qualification_status": "READY"},
    })
    prepared_df = pd.read_csv(state["prepared_data_path"])
    assert len(prepared_df) == len(df)
    assert prepared_df["num"].isna().sum() == 1
    assert prepared_df["num"].max() == 1000.0
    assert state["preparation_manifest"]["preparation_mode"] == "robustness_test_preserve_imperfections"
    os.remove(state["prepared_data_path"])


# ── 5. Generator Compatibility Fallback Is Explicitly Recorded ────────────────

def test_generator_compatibility_fallback_records_reason_and_actual_model(monkeypatch):
    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", _StubGenerator)
    compat = [
        {"generator": "CTGAN", "compatible": False, "status": "INCOMPATIBLE", "reasons": ["Disabled by runtime configuration."]},
        {"generator": "GaussianCopula", "compatible": True, "status": "COMPATIBLE", "reasons": []},
    ]
    _gen, actual, fallback_reason, compat_status = nodes._resolve_generator_with_compatibility(
        "CTGAN", {"epochs": 10}, allow_slow_models=False, compatibility=compat
    )
    assert actual == "GaussianCopula"
    assert fallback_reason is not None and "CTGAN" in fallback_reason
    assert compat_status == "COMPATIBLE"


# ── 6. Prompt-Only Provenance Disclaimer ──────────────────────────────────────

def test_prompt_seed_evaluation_includes_llm_reference_disclaimer(tmp_path):
    df = _make_mixed_df(n=40, seed=5)
    ref_path = tmp_path / "seed.csv"
    synth_path = tmp_path / "synth.csv"
    df.to_csv(ref_path, index=False)
    df.to_csv(synth_path, index=False)

    state = nodes.evaluate_data_node({
        "dataset_id": 30,
        "reference_dataset_id": 30,
        "synthetic_dataset_id": "job-30-synth",
        "generation_job_id": 30,
        "real_data_path": str(ref_path),
        "synthetic_data_path": str(synth_path),
        "evaluation_mode": "standard_reference",
        "provenance_metadata": {
            "dataset_role": "reference",
            "origin": "prompt_seed",
            "provenance_declaration": "llm_generated_seed",
            "authenticity_status": "llm_generated_reference",
        },
        "iteration": 0,
        "max_iterations": 1,
    })
    report = state["evaluation_report"]
    assert report["provenance"]["origin"] == "prompt_seed"
    assert any("LLM-generated seed" in lim for lim in report["limitations"])


# ── 7. Mandatory Backend Release Gate on Download Endpoint ────────────────────

class _FakeQuery:
    def __init__(self, result):
        self._result = result

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._result


class _FakeDB:
    def __init__(self, job, dataset):
        self._job = job
        self._dataset = dataset

    def query(self, model):
        if model is Job:
            return _FakeQuery(self._job)
        if model is Dataset:
            return _FakeQuery(self._dataset)
        return _FakeQuery(None)


@pytest.mark.parametrize(
    ("eval_status", "acc_status", "policy_cfg", "expected_default_code", "expected_release", "expected_approved"),
    [
        ("COMPLETED", "ACCEPTED", True, 200, ReleaseStatus.APPROVED_FOR_RELEASE.value, "true"),
        ("COMPLETED", "REJECTED", True, 403, ReleaseStatus.BLOCKED_REJECTED.value, "false"),
        ("COMPLETED", "UNDETERMINED", True, 403, ReleaseStatus.BLOCKED_UNDETERMINED.value, "false"),
        ("COMPLETED", "UNDETERMINED", False, 200, ReleaseStatus.UNAPPROVED_NO_POLICY.value, "false"),
    ],
)
def test_download_endpoint_enforces_release_gate(
    tmp_path, eval_status, acc_status, policy_cfg, expected_default_code, expected_release, expected_approved
):
    synth_file = tmp_path / "artifact.csv"
    synth_file.write_text("a,b\n1,2\n")

    fake_user = SimpleNamespace(id=1, email="owner@example.com")
    fake_dataset = SimpleNamespace(id=7, name="test_ds", user_id=1)
    fake_job = SimpleNamespace(
        id=99,
        user_id=1,
        dataset_id=7,
        status=JobStatus.COMPLETED,
        synthetic_file_path=str(synth_file),
        evaluation_report_json={
            "evaluation_status": eval_status,
            "acceptance_status": acc_status,
            "quality_accepted": True if acc_status == "ACCEPTED" else (False if acc_status == "REJECTED" else None),
            "acceptance_decision": {
                "policy_configured": policy_cfg,
                "reasons": ["Synthetic check failed."] if acc_status != "ACCEPTED" else [],
            },
        },
    )

    app.dependency_overrides[get_current_user] = lambda: fake_user
    app.dependency_overrides[get_db] = lambda: _FakeDB(fake_job, fake_dataset)
    try:
        client = TestClient(app)
        resp = client.get("/api/jobs/99/download")
        assert resp.status_code == expected_default_code
        if expected_default_code == 200:
            assert resp.headers["X-SynthGen-Release-Status"] == expected_release
            assert resp.headers["X-SynthGen-Quality-Approved"] == expected_approved
            assert resp.headers["X-SynthGen-Inspection-Download"] == "false"
        else:
            body = resp.json()["detail"]
            assert body["release_status"] == expected_release
            assert body["eligible_for_release"] is False

            # Explicit inspection download works and marks headers clearly.
            insp = client.get("/api/jobs/99/download?allow_unapproved=true")
            assert insp.status_code == 200
            assert insp.headers["X-SynthGen-Quality-Approved"] == "false"
            assert insp.headers["X-SynthGen-Inspection-Download"] == "true"
            assert insp.headers["X-SynthGen-Release-Status"] == expected_release
    finally:
        app.dependency_overrides.clear()


def test_user_isolation_blocks_other_user_downloading_job():
    other_user = SimpleNamespace(id=2, email="other@example.com")
    app.dependency_overrides[get_current_user] = lambda: other_user
    app.dependency_overrides[get_db] = lambda: _FakeDB(None, None)
    try:
        client = TestClient(app)
        resp = client.get("/api/jobs/99/download")
        assert resp.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_robustness_evaluator_does_not_penalize_fresh_synthetic_identifier_ids():
    """Regression test found by live SDV benchmark: unique ID columns generating new IDs are not violations."""
    from app.tools.robustness_evaluator import evaluate_robustness_constraints

    ref = pd.DataFrame({
        "user_code": [f"U{i:04d}" for i in range(20)],
        "tier": ["free", "pro"] * 10,
    })
    synth = pd.DataFrame({
        "user_code": [f"SYN_{i:04d}" for i in range(20)],
        "tier": ["free", "pro"] * 10,
    })
    result = evaluate_robustness_constraints(ref, synth)
    assert result["status"] == "COMPLETED"
    assert result["metrics"]["overall_violation_rate"] == 0.0
    assert any("user_code" in w for w in result["warnings"])

    # Explicit allowed_values must STILL be enforced strictly even on unique columns.
    strict_result = evaluate_robustness_constraints(
        ref, synth, constraints={"user_code": {"allowed_values": [f"U{i:04d}" for i in range(20)]}}
    )
    assert strict_result["metrics"]["total_violations"] == 20
