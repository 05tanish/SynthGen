"""Verification tests for Section 15: reference dataset acquisition, provenance, and isolation."""

import hashlib
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.graph import nodes
from app.tools import benchmark_registry
from app.tools.benchmark_registry import (
    BenchmarkAcquisitionError,
    acquire_benchmark_dataset,
    get_benchmark_spec,
    list_benchmarks,
)
from app.tools.provenance import (
    ProvenanceValidationError,
    compute_bytes_sha256,
    safe_resolve_local_source_path,
    split_reference_for_strict_validation,
    validate_comparison_identity,
)


# ── Benchmark Registry & Safety (SSRF, Checksum, Caching, Offline Fallback) ───

def test_benchmark_catalog_exposes_provenance_license_citation_and_compatibility():
    items = list_benchmarks()
    assert len(items) >= 4
    ids = {item["benchmark_id"] for item in items}
    assert {"uci_iris", "uci_wine_quality_red", "openml_diabetes"}.issubset(ids)
    for item in items:
        assert item["source"]
        assert item["dataset_identifier"]
        assert item["original_url"].startswith("https://")
        assert item["license"]
        assert item["citation"]
        assert item["version"]
        assert item["description"]


def test_benchmark_acquisition_downloads_validates_caches_and_verifies_checksum(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_registry.settings, "FILE_STORAGE_PATH", str(tmp_path))

    sample_csv = (
        "5.1,3.5,1.4,0.2,Iris-setosa\n"
        "4.9,3.0,1.4,0.2,Iris-setosa\n"
        "7.0,3.2,4.7,1.4,Iris-versicolor\n"
        "6.3,3.3,6.0,2.5,Iris-virginica\n"
    ).encode("utf-8")

    call_count = {"n": 0}

    class FakeResponse:
        status_code = 200
        headers = {}

        def iter_content(self, chunk_size=65536):
            yield sample_csv

        def close(self):
            pass

    class FakeSession:
        def get(self, url, timeout=30, allow_redirects=False, stream=True):
            call_count["n"] += 1
            assert url.startswith("https://archive.ics.uci.edu/")
            assert allow_redirects is False
            return FakeResponse()

    df1, bytes1, meta1 = acquire_benchmark_dataset("uci_iris", session=FakeSession())
    assert call_count["n"] == 1
    assert len(df1) == 4
    assert meta1["origin"] == "public_benchmark_registry"
    assert meta1["dataset_role"] == "benchmark"
    assert meta1["license"] == "CC BY 4.0"
    assert meta1["file_sha256"] == compute_bytes_sha256(bytes1)
    assert meta1["cache_hit"] is False

    # Second call serves strictly from verified cache without hitting HTTP.
    df2, _bytes2, meta2 = acquire_benchmark_dataset("uci_iris", session=FakeSession())
    assert call_count["n"] == 1
    assert meta2["cache_hit"] is True
    assert len(df2) == 4


def test_benchmark_acquisition_blocks_ssrf_and_invalid_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_registry.settings, "FILE_STORAGE_PATH", str(tmp_path))

    # Path traversal / unknown IDs rejected.
    with pytest.raises(BenchmarkAcquisitionError):
        get_benchmark_spec("../etc/passwd")
    with pytest.raises(BenchmarkAcquisitionError):
        get_benchmark_spec("not_registered")

    # Non-allowlisted / HTTP / private IP URLs blocked.
    with pytest.raises(BenchmarkAcquisitionError, match="HTTPS"):
        benchmark_registry._is_public_https_url("http://archive.ics.uci.edu/data.csv")
    with pytest.raises(BenchmarkAcquisitionError, match="allowlist"):
        benchmark_registry._is_public_https_url("https://evil.example.com/data.csv")
    with pytest.raises(BenchmarkAcquisitionError, match="allowlist"):
        benchmark_registry._is_public_https_url("https://127.0.0.1/secret")


def test_benchmark_acquisition_handles_redirect_to_disallowed_host(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_registry.settings, "FILE_STORAGE_PATH", str(tmp_path))

    class RedirectResponse:
        status_code = 302
        headers = {"Location": "https://169.254.169.254/latest/meta-data/"}

        def close(self):
            pass

    class RedirectSession:
        def get(self, *_args, **_kwargs):
            return RedirectResponse()

    with pytest.raises(BenchmarkAcquisitionError, match="allowlist"):
        acquire_benchmark_dataset("uci_iris", force_refresh=True, session=RedirectSession())


def test_benchmark_acquisition_handles_unavailable_upstream_gracefully(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_registry.settings, "FILE_STORAGE_PATH", str(tmp_path))

    class FailingSession:
        def get(self, *_args, **_kwargs):
            raise ConnectionError("network unreachable")

    with pytest.raises(BenchmarkAcquisitionError, match="Failed to download benchmark dataset"):
        acquire_benchmark_dataset("uci_iris", force_refresh=True, session=FailingSession())


# ── Path Traversal & Identity Guards ──────────────────────────────────────────

def test_safe_resolve_local_source_path_blocks_traversal_and_outside_roots(tmp_path):
    allowed = tmp_path / "storage"
    allowed.mkdir()
    good_file = allowed / "ref.csv"
    good_file.write_text("a,b\n1,2\n")

    assert safe_resolve_local_source_path(str(good_file), allowed_roots=[str(allowed)]) == str(good_file.resolve())

    with pytest.raises(ProvenanceValidationError, match="traversal"):
        safe_resolve_local_source_path(str(allowed / ".." / "secret.csv"), allowed_roots=[str(allowed)])

    outside = tmp_path / "outside.csv"
    outside.write_text("a,b\n1,2\n")
    with pytest.raises(ProvenanceValidationError, match="outside allowed"):
        safe_resolve_local_source_path(str(outside), allowed_roots=[str(allowed)])


def test_validate_comparison_identity_blocks_self_comparison_cross_job_and_tampering(tmp_path):
    ref_file = tmp_path / "ref.csv"
    ref_file.write_text("x,y\n1,2\n")
    good_sha = hashlib.sha256(ref_file.read_bytes()).hexdigest()

    # Valid comparison passes.
    validate_comparison_identity(
        reference_dataset_id=10,
        synthetic_dataset_id="job-5-synthetic",
        generation_job_id=5,
        expected_job_id=5,
        reference_file_path=str(ref_file),
        expected_reference_sha256=good_sha,
        provenance_metadata={"dataset_role": "reference"},
    )

    # Self-comparison rejected.
    with pytest.raises(ProvenanceValidationError, match="self-comparison"):
        validate_comparison_identity(reference_dataset_id=10, synthetic_dataset_id=10)

    # Cross-job contamination rejected.
    with pytest.raises(ProvenanceValidationError, match="Cross-job"):
        validate_comparison_identity(
            reference_dataset_id=10,
            synthetic_dataset_id="job-99-synthetic",
            generation_job_id=99,
            expected_job_id=5,
        )

    # Tampered reference file rejected.
    with pytest.raises(ProvenanceValidationError, match="integrity"):
        validate_comparison_identity(
            reference_dataset_id=10,
            synthetic_dataset_id="job-5-synthetic",
            reference_file_path=str(ref_file),
            expected_reference_sha256="0" * 64,
        )

    # Invalid role rejected.
    with pytest.raises(ProvenanceValidationError, match="dataset_role"):
        validate_comparison_identity(
            reference_dataset_id=10,
            synthetic_dataset_id="job-5-synthetic",
            provenance_metadata={"dataset_role": "fake_verified_truth"},
        )


def test_evaluate_data_node_fails_explicitly_on_self_comparison(tmp_path):
    ref = tmp_path / "ref.csv"
    pd.DataFrame({"x": [1, 2, 3, 4, 5, 6], "y": [0, 1, 0, 1, 0, 1]}).to_csv(ref, index=False)
    result = nodes.evaluate_data_node({
        "dataset_id": 7,
        "reference_dataset_id": 7,
        "synthetic_dataset_id": 7,  # illegal self-comparison
        "real_data_path": str(ref),
        "synthetic_data_path": str(ref),
        "iteration": 0,
        "max_iterations": 1,
    })
    assert result["evaluation_status"] == "FAILED"
    assert result["evaluation_report"]["failed_component"] == "provenance_guard"
    assert "self-comparison" in result["evaluation_report"]["error_message"]


# ── Strict 3-Way Benchmark Split & Cross-Job Isolation ────────────────────────

def test_strict_three_way_benchmark_split_isolates_validation_and_holdout(tmp_path, monkeypatch):
    n = 120
    df = pd.DataFrame({
        "row_id": np.arange(n),
        "x": np.linspace(0, 10, n),
        "label": np.arange(n) % 2,
    })
    train_df, val_df, holdout_df, meta = split_reference_for_strict_validation(
        df, test_size=0.2, validation_size=0.1, random_seed=42, target_column="label", task_type="classification"
    )
    assert meta["split_scheme"] == "train_validation_holdout"
    train_ids, val_ids, hold_ids = set(train_df["row_id"]), set(val_df["row_id"]), set(holdout_df["row_id"])
    assert len(train_ids) + len(val_ids) + len(hold_ids) == n
    assert train_ids.isdisjoint(val_ids)
    assert train_ids.isdisjoint(hold_ids)
    assert val_ids.isdisjoint(hold_ids)

    ref_path = tmp_path / "bench.csv"
    df.to_csv(ref_path, index=False)
    seen_fit_ids = []

    class RecordingGen:
        def __init__(self, parameters=None):
            self.effective_parameters = {}
            self.random_seed_applied = True

        def fit(self, frame):
            seen_fit_ids.extend(frame["row_id"].tolist())

        def generate(self, num_rows, random_seed=None):
            return df[df["row_id"].isin(seen_fit_ids)].sample(n=num_rows, replace=True, random_state=42).reset_index(drop=True)

    monkeypatch.setattr(nodes, "GaussianCopulaGenerator", RecordingGen)
    state = {
        "dataset_id": 101,
        "reference_dataset_id": 101,
        "synthetic_dataset_id": "job-101-synthetic",
        "generation_job_id": 101,
        "real_data_path": str(ref_path),
        "evaluation_mode": "strict_validation",
        "evaluation_config": {
            "evaluation_mode": "strict_validation",
            "target_column": "label",
            "task_type": "classification",
            "test_size": 0.2,
            "validation_size": 0.1,
            "random_seed": 42,
        },
        "provenance_metadata": {
            "dataset_role": "benchmark",
            "origin": "public_benchmark_registry",
            "benchmark_id": "uci_iris",
            "generation_job_id": 101,
        },
        "generation_plan": {"selected_model": "GaussianCopula", "parameters": {}, "random_seed": 42},
        "profile_json": {"summary": {"row_count": 84}},
        "iteration": 0,
        "max_iterations": 1,
    }
    state = nodes.prepare_evaluation_split_node(state)
    state = nodes.generate_data_node(state)
    state = nodes.evaluate_data_node(state)

    assert set(seen_fit_ids).isdisjoint(set(pd.read_csv(state["validation_data_path"])["row_id"]))
    assert set(seen_fit_ids).isdisjoint(set(pd.read_csv(state["holdout_data_path"])["row_id"]))
    assert state["evaluation_report"]["provenance"]["validation_rows"] == len(val_df)
    assert state["evaluation_report"]["provenance"]["holdout_rows"] == len(holdout_df)
    assert state["evaluation_report"]["provenance"]["reference_dataset_id"] == 101
    assert state["evaluation_report"]["provenance"]["synthetic_dataset_id"] == "job-101-synthetic"

    for key in ("train_data_path", "validation_data_path", "holdout_data_path", "synthetic_data_path"):
        p = state.get(key)
        if p and os.path.exists(p):
            os.remove(p)


def test_two_separate_jobs_preserve_distinct_dataset_ids_and_provenance(tmp_path):
    df_a = pd.DataFrame({"a": [1, 2, 3, 4, 5, 6], "y": [0, 1, 0, 1, 0, 1]})
    df_b = pd.DataFrame({"b": [10, 20, 30, 40, 50, 60], "z": ["p", "q", "p", "q", "p", "q"]})
    pa, pb = tmp_path / "a.csv", tmp_path / "b.csv"
    df_a.to_csv(pa, index=False)
    df_b.to_csv(pb, index=False)

    res_a = nodes.evaluate_data_node({
        "dataset_id": 1,
        "reference_dataset_id": 1,
        "synthetic_dataset_id": "job-1-synthetic",
        "generation_job_id": 1,
        "real_data_path": str(pa),
        "synthetic_data_path": str(pa),
        "provenance_metadata": {"dataset_role": "reference", "origin": "user_upload", "generation_job_id": 1},
        "iteration": 0,
        "max_iterations": 1,
    })
    res_b = nodes.evaluate_data_node({
        "dataset_id": 2,
        "reference_dataset_id": 2,
        "synthetic_dataset_id": "job-2-synthetic",
        "generation_job_id": 2,
        "real_data_path": str(pb),
        "synthetic_data_path": str(pb),
        "provenance_metadata": {"dataset_role": "benchmark", "origin": "public_benchmark_registry", "generation_job_id": 2},
        "iteration": 0,
        "max_iterations": 1,
    })

    prov_a = res_a["evaluation_report"]["provenance"]
    prov_b = res_b["evaluation_report"]["provenance"]
    assert prov_a["reference_dataset_id"] == 1
    assert prov_b["reference_dataset_id"] == 2
    assert prov_a["synthetic_dataset_id"] == "job-1-synthetic"
    assert prov_b["synthetic_dataset_id"] == "job-2-synthetic"
    assert prov_a["schema_fingerprint"] != prov_b["schema_fingerprint"]
    assert prov_a["reference_sha256"] != prov_b["reference_sha256"]
    assert prov_a["origin"] == "user_upload"
    assert prov_b["origin"] == "public_benchmark_registry"
