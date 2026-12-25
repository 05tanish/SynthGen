"""Tests ensuring independent benchmark evaluation remains strictly internal-only.

Verifies:
- Ordinary user API responses (jobs, datasets, report sanitization) NEVER expose
  benchmark registry, names, sources, IDs, logs, provenance, or availability.
- Internal admin endpoints fail closed (403) without valid X-Admin-Token.
- Internal automatic benchmark matching runs on locally cached registry items only,
  never touches SDV fitting, never mutates synthetic data, and records NOT_EVALUATED
  internally with an explicit reason when unavailable or incompatible.
"""

from datetime import datetime, timezone
import json
import os
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException

from app.api.routes import datasets as datasets_route
from app.api.routes import jobs as jobs_route
from app.graph import nodes
from app.graph.workflow import build_workflow
from app.tools import benchmark_evaluator, benchmark_registry


def _wine_df(n: int = 80, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    alcohol = rng.normal(10.5, 1.0, n)
    acidity = rng.normal(0.5, 0.15, n)
    quality = np.round(5.5 + 0.8 * (alcohol - 10.5) - 2.0 * (acidity - 0.5) + rng.normal(0, 0.25, n), 1)
    return pd.DataFrame({
        "alcohol": alcohol,
        "volatile_acidity": acidity,
        "quality": quality,
    })


def test_public_evaluation_report_strips_all_internal_benchmark_data():
    raw_report = {
        "evaluation_status": "COMPLETED",
        "evidence_category": "D_INDEPENDENT_BENCHMARK",
        "component_statuses": {
            "schema_fidelity": "COMPLETED",
            "ml_utility": "COMPLETED",
            "evidently_drift": "COMPLETED",
            "independent_benchmark": "COMPLETED",
        },
        "evidently_details": {"status": "COMPLETED"},
        "benchmark_evaluation_details": {
            "status": "COMPLETED",
            "benchmark_provenance": {
                "origin": "public_benchmark_registry",
                "benchmark_id": "uci_adult",
                "dataset_name": "UCI Adult Census Income",
                "benchmark_source": "UCI Machine Learning Repository",
            },
            "metrics": {"TRTR": {"f1_weighted": 0.85}, "TSTR": {"f1_weighted": 0.81}},
        },
        "provenance": {
            "origin": "public_benchmark_registry",
            "dataset_role": "benchmark",
            "provenance_declaration": "public_benchmark_registry",
            "benchmark_id": "uci_adult",
            "benchmark_source": "UCI Machine Learning Repository",
            "benchmark_url": "https://archive.ics.uci.edu/dataset/2/adult",
            "benchmark_version": "1.0",
            "license": "CC BY 4.0",
            "citation": "Becker & Kohavi (1996)",
            "download_timestamp": "2026-12-25T00:00:00Z",
            "authenticity_status": "registered_public_benchmark",
            "schema_fingerprint": "abc123",
        },
        "acceptance_decision": {
            "status": "UNDETERMINED",
            "policy_configured": True,
            "evidence_category": "D_INDEPENDENT_BENCHMARK",
            "summary": "Policy requires independent public benchmark evidence.",
            "reasons": [
                "Benchmark uci_adult was unavailable.",
                "Schema check passed.",
            ],
            "checks": [
                {
                    "criterion": "independent_benchmark_completed",
                    "component": "independent_benchmark",
                    "status": "UNDETERMINED",
                    "reason": "Policy requires independent public benchmark evidence.",
                },
                {
                    "criterion": "schema_valid",
                    "component": "schema",
                    "status": "PASS",
                    "reason": "Schema valid.",
                },
            ],
        },
        "iteration_history": [
            {
                "iteration": 0,
                "component_statuses": {
                    "schema_fidelity": "COMPLETED",
                    "independent_benchmark": "NOT_EVALUATED",
                    "evidently_drift": "COMPLETED",
                },
            }
        ],
        "warnings": [
            "Independently sourced public benchmark evaluation.",
            "Minor skewness drift in age.",
        ],
        "limitations": [
            "No benchmark ML utility score is emitted when compatibility fails.",
            "Privacy indicators are empirical.",
        ],
        "errors": [
            {"component": "independent_benchmark", "message": "uci_adult missing"},
        ],
    }

    public = jobs_route._public_evaluation_report(raw_report)
    serialized = json.dumps(public).lower()

    # Original stored report stays completely untouched for internal auditability
    assert "benchmark_evaluation_details" in raw_report
    assert raw_report["provenance"]["benchmark_id"] == "uci_adult"
    assert raw_report["component_statuses"]["independent_benchmark"] == "COMPLETED"

    # Public report leaks NOTHING about benchmarks
    assert "benchmark_evaluation_details" not in public
    assert "evidently_details" not in public
    assert "independent_benchmark" not in public["component_statuses"]
    assert "evidently_drift" not in public["component_statuses"]
    assert "independent_benchmark" not in public["iteration_history"][0]["component_statuses"]
    assert public["evidence_category"] is None
    assert public["acceptance_decision"]["checks"] == [
        {"criterion": "schema_valid", "component": "schema", "status": "PASS", "reason": "Schema valid."}
    ]
    assert "uci" not in serialized
    assert "openml" not in serialized
    assert "benchmark" not in serialized
    assert public["provenance"]["origin"] == "internal_evaluation"
    assert public["provenance"]["schema_fingerprint"] == "abc123"
    assert "Minor skewness drift in age." in public["warnings"]
    assert "Privacy indicators are empirical." in public["limitations"]


def test_public_dataset_response_strips_internal_benchmark_config_and_provenance():
    fake_dataset = SimpleNamespace(
        id=1,
        name="Customer Dataset",
        source_type="prompt",
        source_filename="https://example.com/file.csv",
        row_count=500,
        column_count=5,
        prompt="Generate customer data",
        schema_json={
            "evaluation_config": {
                "target_column": "churn",
                "independent_benchmark": {
                    "enabled": True,
                    "benchmark_id": "openml_credit_g",
                    "benchmark_source": "OpenML",
                },
            },
            "provenance": {
                "origin": "public_benchmark_registry",
                "dataset_role": "benchmark",
                "provenance_declaration": "public_benchmark_registry",
                "benchmark_id": "openml_credit_g",
                "benchmark_source": "OpenML",
                "benchmark_url": "https://www.openml.org/d/31",
                "license": "Public",
                "citation": "OpenML #31",
            },
        },
        profile_json=None,
        relationships_json=None,
        created_at=datetime.now(timezone.utc),
    )

    resp = datasets_route._sanitize_public_dataset_response(fake_dataset)
    serialized = json.dumps(resp.model_dump(mode="json")).lower()
    assert "independent_benchmark" not in serialized
    assert "openml" not in serialized
    assert "benchmark_id" not in serialized
    assert "benchmark_source" not in serialized
    assert resp.schema_json["evaluation_config"]["target_column"] == "churn"


def test_internal_benchmark_endpoints_fail_closed_without_admin_token(monkeypatch):
    monkeypatch.setattr(datasets_route.settings, "ADMIN_HEALTH_TOKEN", None)
    with pytest.raises(HTTPException) as exc1:
        datasets_route.get_benchmark_catalog(x_admin_token="anything")
    assert exc1.value.status_code == 403

    monkeypatch.setattr(datasets_route.settings, "ADMIN_HEALTH_TOKEN", "secret-token")
    with pytest.raises(HTTPException) as exc2:
        datasets_route.get_benchmark_catalog(x_admin_token="wrong-token")
    assert exc2.value.status_code == 403

    catalog = datasets_route.get_benchmark_catalog(x_admin_token="secret-token")
    assert "benchmarks" in catalog and len(catalog["benchmarks"]) > 0

    monkeypatch.setattr(jobs_route.settings, "ADMIN_HEALTH_TOKEN", None)
    with pytest.raises(HTTPException) as exc3:
        jobs_route.get_internal_evaluation_report(job_id=1, x_admin_token="anything", db=None)
    assert exc3.value.status_code == 403


def test_ordinary_user_cannot_select_benchmark_on_prompt_generation(monkeypatch):
    monkeypatch.setattr(datasets_route.settings, "ADMIN_HEALTH_TOKEN", "secret-token")
    req = datasets_route.PromptGenerationRequest(
        prompt="Generate customer churn records",
        row_count=100,
        benchmark_evaluation_enabled=True,
        benchmark_id="openml_diabetes",
    )
    import asyncio
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            datasets_route.generate_from_prompt(
                request=req,
                x_admin_token=None,
                db=None,
                current_user=SimpleNamespace(id=1),
            )
        )
    assert exc.value.status_code == 403


def test_find_and_evaluate_internal_benchmark_uses_cache_only_and_records_not_evaluated(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_registry.settings, "FILE_STORAGE_PATH", str(tmp_path))
    synth_df = _wine_df(90, seed=3)

    # No cached benchmarks -> NOT_EVALUATED cleanly with zero network calls
    miss = benchmark_evaluator.find_and_evaluate_internal_benchmark(
        synth_df,
        expected_task_type="regression",
        expected_target_name="quality",
    )
    assert miss["status"] == "NOT_EVALUATED"
    assert miss["reason_code"] == "no_compatible_benchmark"

    # Populate a verified local cache entry for uci_wine_quality_red
    spec = benchmark_registry.get_benchmark_spec("uci_wine_quality_red")
    data_path, meta_path = benchmark_registry._safe_cache_paths(spec)
    bench_df = _wine_df(100, seed=9)
    csv_bytes = bench_df.to_csv(index=False).encode("utf-8")
    import hashlib
    sha = hashlib.sha256(csv_bytes).hexdigest()
    data_path.write_bytes(csv_bytes)
    meta_path.write_text(
        json.dumps({
            "benchmark_id": spec.benchmark_id,
            "dataset_name": spec.name,
            "benchmark_source": spec.source,
            "benchmark_url": spec.original_url,
            "license": spec.license,
            "citation": spec.citation,
            "benchmark_version": spec.version,
            "download_timestamp": "2026-12-25T00:00:00Z",
            "file_sha256": sha,
            "origin": "public_benchmark_registry",
            "dataset_role": "benchmark",
        }),
        encoding="utf-8",
    )

    orig_cols = list(synth_df.columns)
    hit = benchmark_evaluator.find_and_evaluate_internal_benchmark(
        synth_df,
        expected_task_type="regression",
        expected_target_name="quality",
    )
    assert list(synth_df.columns) == orig_cols
    assert hit["status"] == "COMPLETED"
    assert hit["evidence_category"] == "D_INDEPENDENT_BENCHMARK"
    assert hit["benchmark_provenance"]["benchmark_id"] == "uci_wine_quality_red"


def test_workflow_records_internal_not_evaluated_without_impacting_public_report(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_registry.settings, "FILE_STORAGE_PATH", str(tmp_path))
    seed_df = _wine_df(80, seed=5)
    seed_path = tmp_path / "seed.csv"
    seed_df.to_csv(seed_path, index=False)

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

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", _StubGen)

    wf = build_workflow()
    state = wf.invoke({
        "dataset_id": 901,
        "reference_dataset_id": 901,
        "synthetic_dataset_id": "job-901-synth",
        "generation_job_id": 901,
        "real_data_path": str(seed_path),
        "evaluation_mode": "prompt_seed",
        "requested_evaluation_mode": "prompt_seed",
        "evaluation_config": {
            "evaluation_mode": "prompt_seed",
            "target_column": "quality",
            "task_type": "regression",
            "test_size": 0.2,
            "random_seed": 42,
            "match_training_size": True,
        },
        "provenance_metadata": {
            "dataset_role": "reference",
            "origin": "prompt_seed",
            "provenance_declaration": "llm_generated_seed",
        },
        "iteration": 0,
        "max_iterations": 1,
    })

    stored = state["evaluation_report"]
    # Stored report records internal NOT_EVALUATED cleanly without failing overall evaluation
    assert stored["evaluation_status"] == "COMPLETED"
    assert stored["benchmark_evaluation_details"]["status"] == "NOT_EVALUATED"
    assert stored["benchmark_evaluation_details"]["reason_code"] == "no_compatible_benchmark"

    # Public report completely omits internal benchmark metadata
    public = jobs_route._public_evaluation_report(stored)
    assert "benchmark_evaluation_details" not in public
    assert "independent_benchmark" not in public["component_statuses"]

    for k in ("prepared_train_data_path", "train_data_path", "holdout_data_path", "synthetic_data_path"):
        if state.get(k) and os.path.exists(state[k]):
            os.remove(state[k])
