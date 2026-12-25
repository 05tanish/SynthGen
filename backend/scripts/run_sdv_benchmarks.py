"""Reproducible SDV generator benchmark runner (GaussianCopula, CTGAN, TVAE).

IMPORTANT:
- Distinguishes real SDV synthesizer benchmarks from the independent marginal
  bootstrap harness validation (`run_phase10_benchmarks.py`).
- Uses strict split-before-training validation (train/holdout isolated).
- Records environment/import/fit failures honestly as FAILED records instead of
  fabricating metrics or silently dropping failed runs.

Usage:
    cd backend
    ./venv/bin/python -m scripts.run_sdv_benchmarks --seeds 42 43 --models GaussianCopula CTGAN TVAE
"""

import argparse
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from app.tools.acceptance_policy import evaluate_acceptance_policy
from app.tools.data_quality_evaluator import evaluate_data_quality
from app.tools.dataset_intelligence import profile_dataset_intelligence
from app.tools.dataset_qualifier import qualify_dataset
from app.tools.ml_utility_evaluator import evaluate_ml_utility
from app.tools.privacy_checker import evaluate_privacy_risk
from app.tools.provenance import compute_bytes_sha256, split_reference_for_strict_validation
from app.tools.robustness_evaluator import evaluate_robustness_constraints
from app.tools.schema_evaluator import evaluate_schema_fidelity
from app.tools.statistical_evaluator import evaluate_statistical_quality


def _build_benchmark_datasets(seed: int = 42) -> List[Dict[str, Any]]:
    rng = np.random.default_rng(seed)
    datasets = []

    # 1. Numerical regression
    x1 = rng.normal(0, 1, 200)
    x2 = rng.normal(5, 2, 200)
    y_reg = 3.0 * x1 - 1.5 * x2 + rng.normal(0, 0.5, 200)
    datasets.append({
        "name": "numerical_regression",
        "df": pd.DataFrame({"x1": x1, "x2": x2, "target": y_reg}),
        "target_column": "target",
        "task_type": "regression",
        "intended_task": "ml_benchmark",
    })

    # 2. Binary classification (mixed numeric + categorical)
    n = 200
    age = rng.integers(18, 70, n).astype(float)
    income = rng.normal(55000, 15000, n)
    region = rng.choice(["north", "south", "east", "west"], n)
    logit = 0.04 * (age - 40) + 0.00004 * (income - 55000) + np.where(region == "north", 0.5, -0.2)
    label_bin = (rng.random(n) < 1 / (1 + np.exp(-logit))).astype(int)
    datasets.append({
        "name": "mixed_binary_classification",
        "df": pd.DataFrame({"age": age, "income": income, "region": region, "target": label_bin}),
        "target_column": "target",
        "task_type": "classification",
        "intended_task": "ml_benchmark",
    })

    # 3. Multiclass classification
    classes = rng.choice(["c0", "c1", "c2"], n, p=[0.4, 0.35, 0.25])
    f1 = np.where(classes == "c0", rng.normal(0, 1, n), np.where(classes == "c1", rng.normal(3, 1, n), rng.normal(-3, 1, n)))
    f2 = rng.normal(0, 2, n)
    datasets.append({
        "name": "multiclass_classification",
        "df": pd.DataFrame({"f1": f1, "f2": f2, "target": classes}),
        "target_column": "target",
        "task_type": "classification",
        "intended_task": "ml_benchmark",
    })

    # 4. Imbalanced classification (10:1)
    y_imb = rng.choice([0, 1], 220, p=[0.9, 0.1])
    x_imb = np.where(y_imb == 1, rng.normal(2.5, 1.0, 220), rng.normal(0.0, 1.0, 220))
    datasets.append({
        "name": "imbalanced_binary",
        "df": pd.DataFrame({"score": x_imb, "cat": rng.choice(["p", "q"], 220), "target": y_imb}),
        "target_column": "target",
        "task_type": "classification",
        "intended_task": "ml_benchmark",
    })

    # 5. Missing values + rare categories
    vals = rng.normal(10, 3, 160)
    vals[rng.choice(160, 25, replace=False)] = np.nan
    cats = list(rng.choice(["common_a", "common_b"], 156)) + ["rare_1", "rare_2", "rare_3", "rare_4"]
    rng.shuffle(cats)
    datasets.append({
        "name": "missing_and_rare_categories",
        "df": pd.DataFrame({"num": vals, "cat": cats}),
        "target_column": None,
        "task_type": None,
        "intended_task": "robustness_test",
    })

    # 6. High-cardinality column
    datasets.append({
        "name": "high_cardinality",
        "df": pd.DataFrame({
            "user_code": [f"U{i:04d}" for i in range(150)],
            "amount": rng.exponential(100, 150),
            "tier": rng.choice(["free", "pro", "ent"], 150),
        }),
        "target_column": None,
        "task_type": None,
        "intended_task": "robustness_test",
    })

    # 7. Small dataset (24 rows)
    datasets.append({
        "name": "small_dataset",
        "df": pd.DataFrame({
            "a": rng.normal(0, 1, 24),
            "b": rng.choice(["x", "y"], 24),
            "target": rng.integers(0, 2, 24),
        }),
        "target_column": "target",
        "task_type": "classification",
        "intended_task": "synthetic_generation",
    })

    return datasets


def _load_sdv_generator_class(model_name: str):
    from app.tools.synthetic_generator import CTGANGenerator, GaussianCopulaGenerator, TVAEGenerator

    mapping = {
        "GaussianCopula": GaussianCopulaGenerator,
        "CTGAN": CTGANGenerator,
        "TVAE": TVAEGenerator,
    }
    return mapping[model_name]


def _probe_sdv_runtime() -> Dict[str, Any]:
    info: Dict[str, Any] = {"sdv_importable": False, "torch_importable": False, "errors": {}}
    try:
        import torch
        info["torch_importable"] = True
        info["torch_version"] = torch.__version__
    except Exception as exc:
        info["errors"]["torch"] = f"{type(exc).__name__}: {exc}"
    try:
        import sdv
        info["sdv_importable"] = True
        info["sdv_version"] = sdv.__version__
    except Exception as exc:
        info["errors"]["sdv"] = f"{type(exc).__name__}: {exc}"
    return info


def run_benchmarks(models: List[str], seeds: List[int], output_dir: Path) -> Dict[str, Any]:
    runtime_probe = _probe_sdv_runtime()
    results: List[Dict[str, Any]] = []
    datasets = _build_benchmark_datasets(seed=42)

    for ds in datasets:
        df = ds["df"]
        ds_sha = compute_bytes_sha256(df.to_csv(index=False).encode("utf-8"))
        profile = profile_dataset_intelligence(
            df, target_column=ds["target_column"], task_type=ds["task_type"]
        )
        qualification = qualify_dataset(
            profile,
            intended_task=ds["intended_task"],
            target_column=ds["target_column"],
            task_type=ds["task_type"],
        )

        for model_name in models:
            for seed in seeds:
                started = time.perf_counter()
                record: Dict[str, Any] = {
                    "dataset": ds["name"],
                    "dataset_sha256": ds_sha,
                    "row_count": int(len(df)),
                    "column_count": int(len(df.columns)),
                    "intended_task": ds["intended_task"],
                    "qualification_status": qualification["qualification_status"],
                    "model": model_name,
                    "seed": int(seed),
                    "benchmark_type": "real_sdv_generator",
                }
                if not runtime_probe["sdv_importable"]:
                    record["status"] = "FAILED_ENVIRONMENT_BLOCKER"
                    record["error"] = runtime_probe["errors"].get("sdv") or "SDV is not importable in this Python environment."
                    record["runtime_seconds"] = round(time.perf_counter() - started, 4)
                    results.append(record)
                    continue

                try:
                    train_df, holdout_df, split_meta = split_reference_for_strict_validation(
                        df,
                        test_size=0.25,
                        random_seed=seed,
                        target_column=ds["target_column"],
                        task_type=ds["task_type"],
                    )
                    gen_cls = _load_sdv_generator_class(model_name)
                    params = {"epochs": 20} if model_name in {"CTGAN", "TVAE"} else {}
                    generator = gen_cls(parameters=params)
                    generator.fit(train_df)
                    synth_df = generator.generate(num_rows=len(train_df), random_seed=seed)

                    schema_res = evaluate_schema_fidelity(train_df, synth_df)
                    dq_res = evaluate_data_quality(train_df, synth_df, schema_result=schema_res)
                    stat_res = evaluate_statistical_quality(train_df, synth_df, schema_result=schema_res)
                    priv_res = evaluate_privacy_risk(train_df, synth_df, random_seed=seed)
                    rob_res = evaluate_robustness_constraints(train_df, synth_df)
                    ml_res = evaluate_ml_utility(
                        train_df,
                        synth_df,
                        target_column=ds["target_column"],
                        task_type=ds["task_type"],
                        random_seed=seed,
                        real_train_data=train_df,
                        real_test_data=holdout_df,
                        holdout_isolated=True,
                    )
                    policy = "ml_development" if ds["intended_task"] == "ml_benchmark" else "general"
                    decision = evaluate_acceptance_policy(
                        evaluation_status="COMPLETED",
                        evaluation_mode="strict_validation",
                        schema_details=schema_res,
                        statistical_details=stat_res,
                        privacy_details=priv_res,
                        ml_utility_details=ml_res,
                        robustness_details=rob_res,
                        policy=policy,
                        holdout_isolated=True,
                    )
                    record["status"] = "COMPLETED"
                    record["split_metadata"] = split_meta
                    record["effective_parameters"] = generator.effective_parameters
                    record["schema_valid"] = schema_res.get("valid")
                    record["duplicate_rate_synth"] = (dq_res.get("metrics") or {}).get("synthetic_duplicate_rate")
                    record["exact_match_rate"] = ((priv_res.get("metrics") or {}).get("exact_match") or {}).get("synthetic_row_match_rate")
                    record["nn_distance_p05"] = (
                        ((priv_res.get("metrics") or {}).get("nearest_neighbor_distance") or {})
                        .get("distance_quantiles", {})
                        .get("0.05")
                    )
                    record["ml_status"] = ml_res.get("status")
                    record["ml_metrics"] = ml_res.get("metrics") if ml_res.get("status") == "COMPLETED" else None
                    record["acceptance_status"] = decision.status.value
                    record["policy_profile"] = policy
                    record["rejection_reasons"] = list(decision.reasons)
                except Exception as exc:
                    record["status"] = "FAILED_MODEL_RUN"
                    record["error"] = f"{type(exc).__name__}: {exc}"
                record["runtime_seconds"] = round(time.perf_counter() - started, 4)
                results.append(record)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    payload = {
        "benchmark_suite": "sdv_real_generators_v1",
        "timestamp_utc": timestamp,
        "environment": {
            "platform": platform.platform(),
            "python_version": sys.version.split()[0],
            "logical_cpu_count": os.cpu_count(),
            "runtime_probe": runtime_probe,
        },
        "models_requested": models,
        "seeds": seeds,
        "total_runs": len(results),
        "completed_runs": sum(1 for r in results if r["status"] == "COMPLETED"),
        "failed_runs": sum(1 for r in results if r["status"] != "COMPLETED"),
        "results": results,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f"sdv_benchmark_{timestamp}.json"
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    payload["output_path"] = str(out_path)
    return payload


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=["GaussianCopula", "CTGAN", "TVAE"])
    parser.add_argument("--seeds", nargs="+", type=int, default=[42, 43])
    parser.add_argument("--output-dir", default="benchmark_results")
    args = parser.parse_args()
    summary = run_benchmarks(args.models, args.seeds, Path(args.output_dir))
    print(
        f"SDV benchmark finished: {summary['completed_runs']} completed, "
        f"{summary['failed_runs']} failed / {summary['total_runs']} total "
        f"-> {summary['output_path']}"
    )


if __name__ == "__main__":
    main()
