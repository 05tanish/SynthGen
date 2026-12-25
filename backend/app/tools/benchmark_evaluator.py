"""Optional independent public benchmark ML utility evaluator for prompt-based runs.

Design guarantees:
- Strictly reuses `benchmark_registry`, `provenance`, `schema_evaluator`, and
  `ml_utility_evaluator` (no duplicate registry or ML evaluator).
- Never feeds benchmark data into SeedGeneratorAgent, preprocessing fitting for
  generation, SDV training, planning, or optimization.
- Fails closed with status='NOT_EVALUATED' and explicit reason_code whenever
  domain/task/target/feature/type/sample compatibility cannot be established.
- Never silently merges or replaces seed-based ML utility results.
"""

from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from app.tools.benchmark_registry import (
    BENCHMARK_REGISTRY,
    BenchmarkAcquisitionError,
    _safe_cache_paths,
    acquire_benchmark_dataset,
    get_benchmark_spec,
)
from app.tools.ml_utility_evaluator import evaluate_ml_utility, validate_ml_utility_target
from app.tools.provenance import split_reference_for_strict_validation
from app.tools.schema_evaluator import _type_family


BENCHMARK_EVAL_DISCLAIMER = (
    "Independently sourced public benchmark evaluation. Measures predictive pattern "
    "generalization onto this specific public benchmark only and does not guarantee "
    "universal real-world performance."
)


def _not_evaluated(
    reason_code: str,
    reason: str,
    *,
    benchmark_provenance: Optional[Dict[str, Any]] = None,
    compatibility: Optional[Dict[str, Any]] = None,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "status": "NOT_EVALUATED",
        "reason_code": reason_code,
        "reason": reason,
        "evidence_category": None,
        "metrics": {},
        "metric_differences": {},
        "compatibility": compatibility or {"compatible": False, "reason_code": reason_code},
        "benchmark_provenance": benchmark_provenance or {},
        "provenance_notice": BENCHMARK_EVAL_DISCLAIMER,
        "warnings": list(warnings or [reason]),
        "errors": [],
        "limitations": [
            BENCHMARK_EVAL_DISCLAIMER,
            "No benchmark ML utility score is emitted when compatibility or sample sufficiency fails.",
        ],
    }


def _split_temporal_benchmark(
    frame: pd.DataFrame,
    temporal_column: str,
    test_size: float,
) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, Any]]:
    """Time-aware ordered split (earliest rows train, latest rows untouched test)."""
    parsed = pd.to_datetime(frame[temporal_column], errors="coerce", format="mixed")
    if parsed.isna().all():
        raise ValueError(f"Temporal column '{temporal_column}' contains no parseable timestamps.")
    order = parsed.argsort(kind="mergesort")
    ordered = frame.iloc[order].reset_index(drop=True)
    split_idx = max(1, int(round(len(ordered) * (1.0 - float(test_size)))))
    if split_idx >= len(ordered):
        split_idx = len(ordered) - 1
    train_df = ordered.iloc[:split_idx].reset_index(drop=True)
    test_df = ordered.iloc[split_idx:].reset_index(drop=True)
    meta = {
        "split_performed_before_evaluation": True,
        "split_scheme": "temporal_ordered_train_test",
        "temporal_column": temporal_column,
        "test_size": float(test_size),
        "train_rows": int(len(train_df)),
        "holdout_rows": int(len(test_df)),
        "stratified": False,
    }
    return train_df, test_df, meta


def evaluate_against_independent_benchmark(
    synthetic_df: pd.DataFrame,
    *,
    benchmark_id: str,
    benchmark_target_column: Optional[str] = None,
    benchmark_feature_mapping: Optional[Dict[str, str]] = None,
    expected_task_type: Optional[str] = None,
    expected_target_name: Optional[str] = None,
    random_seed: int = 42,
    test_size: float = 0.2,
    match_training_size: bool = True,
    temporal_column: Optional[str] = None,
    min_usable_rows: int = 20,
    min_samples_per_class: int = 3,
    min_holdout_rows: int = 4,
    evaluation_run_id: Optional[str] = None,
    benchmark_df: Optional[pd.DataFrame] = None,
    benchmark_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Validate compatibility and evaluate synthetic data against an independent benchmark."""
    try:
        spec = get_benchmark_spec(benchmark_id)
    except BenchmarkAcquisitionError as exc:
        return _not_evaluated("unknown_benchmark", str(exc))

    # Acquire from existing registry (or use injected deterministic fixture in tests).
    if benchmark_df is None:
        try:
            benchmark_df, _csv_bytes, acquired_meta = acquire_benchmark_dataset(benchmark_id)
        except BenchmarkAcquisitionError as exc:
            return _not_evaluated("benchmark_acquisition_failed", str(exc))
        bench_meta = dict(acquired_meta)
    else:
        bench_meta = dict(benchmark_meta or {})
        bench_meta.setdefault("benchmark_id", spec.benchmark_id)
        bench_meta.setdefault("dataset_name", spec.name)
        bench_meta.setdefault("benchmark_source", spec.source)
        bench_meta.setdefault("benchmark_url", spec.original_url)
        bench_meta.setdefault("license", spec.license)
        bench_meta.setdefault("citation", spec.citation)
        bench_meta.setdefault("benchmark_version", spec.version)
        bench_meta.setdefault("origin", "public_benchmark_registry")
        bench_meta.setdefault("dataset_role", "benchmark")

    target_col = benchmark_target_column or spec.target_column
    task_type = spec.task_type
    mapping: Dict[str, str] = dict(benchmark_feature_mapping or {})

    benchmark_provenance = {
        "origin": "public_benchmark_registry",
        "dataset_role": "benchmark",
        "benchmark_id": spec.benchmark_id,
        "dataset_name": bench_meta.get("dataset_name") or spec.name,
        "benchmark_source": bench_meta.get("benchmark_source") or spec.source,
        "benchmark_url": bench_meta.get("benchmark_url") or spec.original_url,
        "license": bench_meta.get("license") or spec.license,
        "citation": bench_meta.get("citation") or spec.citation,
        "benchmark_version": bench_meta.get("benchmark_version") or spec.version,
        "download_timestamp": bench_meta.get("download_timestamp"),
        "file_sha256": bench_meta.get("file_sha256"),
        "evaluation_run_id": evaluation_run_id,
        "target_column": target_col,
        "task_type": task_type,
        "feature_mapping": mapping,
        "authenticity_note": "Independently sourced public benchmark from curated registry.",
    }

    # 1. Task & target existence checks
    if not target_col or task_type not in {"classification", "regression"}:
        return _not_evaluated(
            "benchmark_missing_target_or_task",
            f"Benchmark '{spec.benchmark_id}' does not define a valid target column and task type for ML evaluation.",
            benchmark_provenance=benchmark_provenance,
        )
    if target_col not in benchmark_df.columns:
        return _not_evaluated(
            "benchmark_target_missing",
            f"Benchmark target column '{target_col}' is not present in benchmark '{spec.benchmark_id}'.",
            benchmark_provenance=benchmark_provenance,
        )
    if expected_task_type and expected_task_type != task_type:
        return _not_evaluated(
            "incompatible_task_type",
            f"Task mismatch: prompt/seed task is '{expected_task_type}', but benchmark '{spec.benchmark_id}' is '{task_type}'.",
            benchmark_provenance=benchmark_provenance,
        )

    # 2. Target semantics guard — do NOT silently match unrelated target columns!
    explicit_target_mapped = target_col in mapping
    if (
        expected_target_name
        and expected_target_name.strip().lower() != target_col.strip().lower()
        and not explicit_target_mapped
    ):
        return _not_evaluated(
            "incompatible_target_semantics",
            (
                f"Prompt/seed target '{expected_target_name}' does not match benchmark target '{target_col}' "
                "and no explicit target mapping was confirmed by the user. "
                "Refusing to compare potentially unrelated targets."
            ),
            benchmark_provenance=benchmark_provenance,
        )

    # 3. Apply explicit feature/target mapping on a COPY of synthetic_df (never mutates artifact!)
    bench_features = [c for c in benchmark_df.columns if c != target_col]
    synth_work = synthetic_df.copy(deep=True)
    rename_map: Dict[str, str] = {}
    for bench_col, synth_col in mapping.items():
        if bench_col not in benchmark_df.columns:
            return _not_evaluated(
                "invalid_mapping_benchmark_column",
                f"Mapping references benchmark column '{bench_col}' which does not exist in '{spec.benchmark_id}'.",
                benchmark_provenance=benchmark_provenance,
            )
        if synth_col not in synth_work.columns:
            return _not_evaluated(
                "invalid_mapping_synthetic_column",
                f"Mapping references synthetic column '{synth_col}' which does not exist in generated data.",
                benchmark_provenance=benchmark_provenance,
            )
        if synth_col != bench_col:
            rename_map[synth_col] = bench_col

    if rename_map:
        # Ensure renaming doesn't create duplicate columns.
        target_names = [rename_map.get(c, c) for c in synth_work.columns]
        if len(target_names) != len(set(target_names)):
            return _not_evaluated(
                "mapping_collision",
                "Column mapping would produce duplicate column names in synthetic evaluation copy.",
                benchmark_provenance=benchmark_provenance,
            )
        synth_work = synth_work.rename(columns=rename_map)

    if target_col not in synth_work.columns:
        return _not_evaluated(
            "missing_target_in_synthetic",
            f"Generated synthetic data does not contain mapped benchmark target column '{target_col}'.",
            benchmark_provenance=benchmark_provenance,
        )

    missing_features = [c for c in bench_features if c not in synth_work.columns]
    if missing_features:
        return _not_evaluated(
            "missing_required_features",
            f"Synthetic data is missing required benchmark feature column(s): {missing_features}.",
            benchmark_provenance=benchmark_provenance,
            compatibility={"compatible": False, "missing_features": missing_features, "mapping_applied": mapping},
        )

    # 4. Data-type family compatibility check
    type_mismatches = []
    for col in [target_col, *bench_features]:
        b_fam = _type_family(benchmark_df[col])
        s_fam = _type_family(synth_work[col])
        if b_fam != s_fam and not ({b_fam, s_fam} <= {"numeric", "boolean"}):
            type_mismatches.append({"column": str(col), "benchmark_type": b_fam, "synthetic_type": s_fam})
    if type_mismatches:
        return _not_evaluated(
            "incompatible_feature_types",
            f"Type mismatch between benchmark and synthetic columns: {type_mismatches}.",
            benchmark_provenance=benchmark_provenance,
            compatibility={"compatible": False, "type_mismatches": type_mismatches, "mapping_applied": mapping},
        )

    # 5. Split benchmark cleanly (temporal when specified, else stratified/reproducible).
    try:
        if temporal_column and temporal_column in benchmark_df.columns:
            bench_train, bench_test, split_meta = _split_temporal_benchmark(benchmark_df, temporal_column, test_size)
        else:
            bench_train, bench_test, split_meta = split_reference_for_strict_validation(
                benchmark_df,
                test_size=test_size,
                random_seed=random_seed,
                target_column=target_col,
                task_type=task_type,
            )
    except Exception as exc:
        return _not_evaluated(
            "benchmark_split_failed",
            f"Unable to split independent benchmark safely: {exc}",
            benchmark_provenance=benchmark_provenance,
        )

    # 6. Validate benchmark target eligibility & sample sufficiency on training split
    elig = validate_ml_utility_target(
        bench_train,
        target_column=target_col,
        task_type=task_type,
        min_usable_rows=min_usable_rows,
        min_samples_per_class=min_samples_per_class,
        min_holdout_rows=min_holdout_rows,
        holdout_rows_available=len(bench_test),
    )
    if not elig["valid"]:
        return _not_evaluated(
            elig.get("reason_code") or "benchmark_ineligible",
            elig["reason"],
            benchmark_provenance=benchmark_provenance,
            compatibility={"compatible": False, "eligibility_check": elig, "mapping_applied": mapping},
            warnings=elig.get("warnings"),
        )

    # 7. Run TRTR vs TSTR strictly against untouched benchmark holdout.
    ml_res = evaluate_ml_utility(
        bench_train,
        synth_work[list(benchmark_df.columns)],
        target_column=target_col,
        task_type=task_type,
        random_seed=random_seed,
        real_train_data=bench_train,
        real_test_data=bench_test,
        holdout_isolated=True,
        match_training_size=match_training_size,
        reference_source="public_benchmark_registry",
        min_usable_rows=min_usable_rows,
        min_samples_per_class=min_samples_per_class,
        min_holdout_rows=min_holdout_rows,
    )

    if ml_res.get("status") != "COMPLETED":
        return _not_evaluated(
            ml_res.get("reason_code") or "benchmark_ml_incomplete",
            ml_res.get("reason") or (ml_res.get("errors") or [{}])[0].get("message") or "Benchmark ML utility did not complete.",
            benchmark_provenance=benchmark_provenance,
            compatibility={"compatible": True, "mapping_applied": mapping, "type_mismatches": []},
            warnings=ml_res.get("warnings"),
        )

    warnings = list(ml_res.get("warnings") or [])
    warnings.append(BENCHMARK_EVAL_DISCLAIMER)
    return {
        **ml_res,
        "status": "COMPLETED",
        "evidence_category": "D_INDEPENDENT_BENCHMARK",
        "evaluation_mode": "independent_benchmark",
        "reference_source": "public_benchmark_registry",
        "benchmark_provenance": benchmark_provenance,
        "split_metadata": split_meta,
        "compatibility": {
            "compatible": True,
            "mapping_applied": mapping,
            "missing_features": [],
            "type_mismatches": [],
            "temporal_column": temporal_column,
        },
        "provenance_notice": BENCHMARK_EVAL_DISCLAIMER,
        "warnings": warnings,
        "limitations": [BENCHMARK_EVAL_DISCLAIMER, *(ml_res.get("limitations") or [])],
    }


def find_and_evaluate_internal_benchmark(
    synthetic_df: pd.DataFrame,
    *,
    expected_task_type: Optional[str] = None,
    expected_target_name: Optional[str] = None,
    random_seed: int = 42,
    test_size: float = 0.2,
    match_training_size: bool = True,
    min_usable_rows: int = 20,
    min_samples_per_class: int = 3,
    min_holdout_rows: int = 4,
    evaluation_run_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Internal-only automatic benchmark lookup using locally cached registry entries only.

    Guarantees:
    - Never performs external network downloads during normal user jobs.
    - Never touches seed generation, SDV training, or model tuning.
    - Matches strictly on task type, target column semantics, full feature presence,
      and data-type compatibility — never guesses unrelated targets.
    - Records `status='NOT_EVALUATED'` with an explicit reason when no cached
      compatible benchmark is available.
    """
    if synthetic_df is None or synthetic_df.empty:
        return _not_evaluated(
            "empty_synthetic_data",
            "Synthetic dataset is empty; internal benchmark evaluation skipped.",
        )

    if not expected_target_name:
        return _not_evaluated(
            "no_target_for_internal_benchmark",
            "No target column was configured; cannot match an independent benchmark safely.",
        )

    target_lower = expected_target_name.strip().lower()
    cached_checked: List[str] = []
    incompatibility_reasons: List[str] = []

    for bid, spec in BENCHMARK_REGISTRY.items():
        if not spec.target_column or spec.task_type not in {"classification", "regression"}:
            continue
        if expected_task_type and expected_task_type != spec.task_type:
            continue
        if spec.target_column.strip().lower() != target_lower:
            continue

        try:
            data_path, meta_path = _safe_cache_paths(spec)
        except BenchmarkAcquisitionError:
            continue
        if not (data_path.exists() and meta_path.exists()):
            continue

        cached_checked.append(bid)
        try:
            bench_df, _csv_bytes, bench_meta = acquire_benchmark_dataset(bid)
        except BenchmarkAcquisitionError as exc:
            incompatibility_reasons.append(f"{bid}: cache_load_failed ({exc})")
            continue

        if spec.target_column not in bench_df.columns:
            incompatibility_reasons.append(f"{bid}: target_missing")
            continue

        # Map exact target/feature columns safely (case-insensitive exact match only).
        synth_lookup = {str(c).strip().lower(): str(c) for c in synthetic_df.columns}
        mapping: Dict[str, str] = {}
        missing: List[str] = []
        for col in bench_df.columns:
            matched_synth = synth_lookup.get(str(col).strip().lower())
            if matched_synth is None:
                missing.append(str(col))
            else:
                mapping[str(col)] = matched_synth
        if missing:
            incompatibility_reasons.append(f"{bid}: missing_columns={missing[:5]}")
            continue

        result = evaluate_against_independent_benchmark(
            synthetic_df,
            benchmark_id=bid,
            benchmark_target_column=spec.target_column,
            benchmark_feature_mapping=mapping,
            expected_task_type=expected_task_type or spec.task_type,
            expected_target_name=spec.target_column,
            random_seed=random_seed,
            test_size=test_size,
            match_training_size=match_training_size,
            min_usable_rows=min_usable_rows,
            min_samples_per_class=min_samples_per_class,
            min_holdout_rows=min_holdout_rows,
            evaluation_run_id=evaluation_run_id,
            benchmark_df=bench_df,
            benchmark_meta=bench_meta,
        )
        if result.get("status") == "COMPLETED":
            return result
        incompatibility_reasons.append(f"{bid}: {result.get('reason_code') or 'incompatible'}")

    if not cached_checked:
        return _not_evaluated(
            "no_compatible_benchmark",
            "No cached independent benchmark matched the task and target column.",
            compatibility={"compatible": False, "candidates_checked": 0},
        )
    return _not_evaluated(
        "no_compatible_benchmark",
        f"Checked {len(cached_checked)} cached benchmark candidate(s); none passed compatibility ({'; '.join(incompatibility_reasons[:5])}).",
        compatibility={
            "compatible": False,
            "candidates_checked": len(cached_checked),
            "details": incompatibility_reasons,
        },
    )
