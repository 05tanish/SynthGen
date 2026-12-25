"""Tests for Phases 2-6 & 10: dataset intelligence, qualification, preparation, compatibility, and benchmarks."""

import json
import numpy as np
import pandas as pd
import pytest

from app.tools import benchmark_registry
from app.tools.benchmark_registry import acquire_benchmark_dataset, list_benchmarks
from app.tools.data_preparation import PreparationConfig, fit_and_apply_preparation
from app.tools.dataset_intelligence import profile_dataset_intelligence
from app.tools.dataset_qualifier import CONDITIONALLY_READY, READY, UNSUITABLE, qualify_dataset
from app.tools.generator_compatibility import assess_generator_compatibility
from scripts import run_phase10_benchmarks as phase10


# ── Phase 2: World Bank & Expanded Registry ───────────────────────────────────

def test_expanded_registry_includes_uci_openml_and_worldbank():
    items = list_benchmarks()
    sources = {item["source"] for item in items}
    assert "UCI Machine Learning Repository" in sources
    assert "OpenML" in sources
    assert "World Bank Open Data" in sources
    ids = {item["benchmark_id"] for item in items}
    assert {"uci_iris", "uci_car", "uci_heart_cleveland", "openml_diabetes", "worldbank_gdp_per_capita"}.issubset(ids)


def test_worldbank_json_parser_handles_official_api_envelope(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_registry.settings, "FILE_STORAGE_PATH", str(tmp_path))
    payload = [
        {"page": 1, "pages": 1, "total": 2},
        [
            {"indicator": {"id": "NY.GDP.PCAP.CD"}, "country": {"id": "US", "value": "United States"}, "countryiso3code": "USA", "date": "2022", "value": 76329.58, "unit": ""},
            {"indicator": {"id": "NY.GDP.PCAP.CD"}, "country": {"id": "IN", "value": "India"}, "countryiso3code": "IND", "date": "2022", "value": 2410.89, "unit": ""},
        ],
    ]
    raw = json.dumps(payload).encode("utf-8")

    class FakeResp:
        status_code = 200
        headers = {}

        def iter_content(self, chunk_size=65536):
            yield raw

        def close(self):
            pass

    class FakeSession:
        def get(self, url, **_kwargs):
            assert url.startswith("https://api.worldbank.org/")
            return FakeResp()

    df, _bytes, meta = acquire_benchmark_dataset("worldbank_gdp_per_capita", force_refresh=True, session=FakeSession())
    assert len(df) == 2
    assert set(df.columns) == {"country_code", "country_name", "indicator_id", "year", "value", "unit"}
    assert meta["benchmark_source"] == "World Bank Open Data"
    assert meta["license"] == "CC BY 4.0"


# ── Phase 3: Comprehensive Profiling ──────────────────────────────────────────

def test_dataset_intelligence_detects_quality_issues_outliers_and_leakage():
    n = 60
    x = np.linspace(1.0, 60.0, n)
    x_out = x.copy()
    x_out[-1] = 1000.0
    x_out[0] = np.nan
    df = pd.DataFrame({
        "user_id": [f"id_{i}" for i in range(n)],
        "metric": x_out,
        "leaky_copy": x * 2.0,
        "target": x,
        "category": ["Yes" if i % 2 == 0 else " yes " for i in range(n)],
        "constant_col": ["same"] * n,
    })
    profile = profile_dataset_intelligence(df, target_column="target", task_type="regression")
    s = profile["summary"]
    assert s["row_count"] == n
    assert s["column_count"] == 6
    assert s["constant_column_count"] == 1
    assert s["inconsistent_category_column_count"] == 1
    assert s["potential_identifier_count"] >= 1
    assert s["leakage_warning_count"] >= 1
    assert "metric" in profile["outliers"]


# ── Phase 4: Qualification Engine ─────────────────────────────────────────────

def test_qualifier_ready_conditionally_ready_and_unsuitable():
    rng = np.random.default_rng(7)
    clean_df = pd.DataFrame({
        "x": np.linspace(0, 10, 80),
        "c": rng.choice(["a", "b"], size=80),
        "label": rng.choice([0, 1], size=80),
    })
    clean_prof = profile_dataset_intelligence(clean_df, target_column="label", task_type="classification")
    prov_bench = {"origin": "public_benchmark_registry", "license": "CC BY 4.0", "authenticity_status": "registered_public_benchmark"}
    ready = qualify_dataset(clean_prof, intended_task="ml_benchmark", target_column="label", task_type="classification", provenance=prov_bench)
    assert ready["qualification_status"] == READY

    # Missing values are conditionally ready for standard generation, unsuitable if complete records required.
    miss_df = clean_df.copy()
    miss_df.loc[0, "x"] = np.nan
    miss_prof = profile_dataset_intelligence(miss_df, target_column="label", task_type="classification")
    cond = qualify_dataset(miss_prof, intended_task="synthetic_generation", provenance=prov_bench)
    assert cond["qualification_status"] == CONDITIONALLY_READY
    unsuit = qualify_dataset(miss_prof, intended_task="synthetic_generation", require_complete_records=True, provenance=prov_bench)
    assert unsuit["qualification_status"] == UNSUITABLE

    # Missing values remain READY for robustness_test!
    rob = qualify_dataset(miss_prof, intended_task="robustness_test", provenance=prov_bench)
    assert rob["dimensions"]["completeness"]["status"] == READY

    # Tiny dataset is UNSUITABLE.
    tiny_prof = profile_dataset_intelligence(clean_df.iloc[:4])
    assert qualify_dataset(tiny_prof)["qualification_status"] == UNSUITABLE


def test_imbalanced_target_is_not_automatically_unsuitable():
    y = [0] * 95 + [1] * 5
    df = pd.DataFrame({"x": np.arange(100, dtype=float), "label": y})
    prof = profile_dataset_intelligence(df, target_column="label", task_type="classification")
    res = qualify_dataset(
        prof,
        intended_task="ml_benchmark",
        target_column="label",
        task_type="classification",
        provenance={"origin": "public_benchmark_registry", "license": "CC BY 4.0"},
    )
    assert res["qualification_status"] == READY
    assert prof["class_imbalance"]["is_imbalanced"] is True


# ── Phase 5: Non-destructive Reversible Preparation & No Leakage ──────────────

def test_preparation_never_mutates_original_and_prevents_holdout_leakage():
    train = pd.DataFrame({
        "val": [1.0, 2.0, 3.0, np.nan, 100.0],
        "cat": ["Yes", " yes ", "No", None, "Yes"],
    })
    holdout = pd.DataFrame({
        "val": [np.nan, 5000.0],  # huge holdout value must NOT influence train median!
        "cat": [None, "No"],
    })
    orig_train_copy = train.copy(deep=True)

    cfg = PreparationConfig(
        normalize_whitespace_case=True,
        missing_strategy="impute_median_mode",
        cap_outliers_iqr=False,
    )
    prep_train, manifest_train, stats = fit_and_apply_preparation(train, cfg)
    prep_holdout, manifest_holdout, _ = fit_and_apply_preparation(holdout, cfg, fitted_stats=stats)

    # Original DataFrame strictly untouched!
    pd.testing.assert_frame_equal(train, orig_train_copy)
    assert manifest_train["original_mutated"] is False
    assert manifest_train["transformation_count"] >= 2
    assert manifest_holdout["fit_scope"] == "applied_from_training_stats"
    # Holdout NaN must be imputed using TRAIN median (2.5), NOT holdout value (5000.0)!
    assert stats["imputation"]["val"] == pytest.approx(2.5)
    assert prep_holdout.loc[0, "val"] == pytest.approx(2.5)
    assert prep_train.loc[4, "val"] == pytest.approx(100.0)  # outlier preserved (opt-in off)


# ── Phase 6: Generator Compatibility ──────────────────────────────────────────

def test_generator_compatibility_respects_runtime_flag_and_data_shape():
    df = pd.DataFrame({"x": np.arange(50, dtype=float), "c": ["a", "b"] * 25})
    prof = profile_dataset_intelligence(df)
    compat_fast = assess_generator_compatibility(prof, allow_slow_models=False)
    by_name = {item["generator"]: item for item in compat_fast}
    assert by_name["GaussianCopula"]["compatible"] is True
    assert by_name["CTGAN"]["compatible"] is False
    assert "ALLOW_SLOW_MODELS" in " ".join(by_name["CTGAN"]["reasons"])

    compat_all = assess_generator_compatibility(prof, allow_slow_models=True)
    assert all(item["compatible"] for item in compat_all)


# ── Phase 10: Dual Benchmark Suites ───────────────────────────────────────────

def test_phase10_quality_and_robustness_suites_run_deterministically():
    q = phase10.run_suite("quality", {"mixed_binary_classification": phase10.build_quality_suite(42)["mixed_binary_classification"]}, [42])
    r = phase10.run_suite("robustness", {"missing_values": phase10.build_robustness_suite(42)["missing_values"]}, [42])
    assert q["runs"][0]["status"] == "COMPLETED"
    assert q["runs"][0]["generator"] == "independent_marginal_bootstrap_baseline"
    assert r["runs"][0]["status"] == "COMPLETED"
    assert r["runs"][0]["qualification_status"] in {READY, CONDITIONALLY_READY}
