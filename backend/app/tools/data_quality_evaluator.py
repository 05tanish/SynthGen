"""Independent data-quality evaluator comparing reference and synthetic tables."""

from collections import Counter
from typing import Any, Dict, List


_RARE_MAX_PROPORTION = 0.05
_RARE_MAX_COUNT = 5
_TOP_MISSING_PATTERNS = 10


def _missingness_signatures(frame) -> Counter:
    """Count row-level null bitmask signatures (capped to string keys)."""
    signatures: Counter = Counter()
    null_matrix = frame.isna().to_numpy(dtype=bool)
    columns = [str(c) for c in frame.columns]
    for row in null_matrix:
        missing_cols = tuple(columns[idx] for idx, is_null in enumerate(row) if is_null)
        signatures[missing_cols] += 1
    return signatures


def evaluate_data_quality(
    reference_data,
    synthetic_data,
    *,
    schema_result: Dict[str, Any] = None,
    rare_max_proportion: float = _RARE_MAX_PROPORTION,
    rare_max_count: int = _RARE_MAX_COUNT,
) -> Dict[str, Any]:
    """Evaluate missingness patterns, duplicates, invalid values, and rare categories."""
    import numpy as np
    import pandas as pd
    from app.tools.schema_evaluator import _type_family, evaluate_schema_fidelity

    schema = schema_result or evaluate_schema_fidelity(reference_data, synthetic_data)
    if reference_data.empty or synthetic_data.empty:
        return {
            "status": "INCOMPLETE",
            "metrics": {},
            "warnings": ["Reference or synthetic dataset is empty; data-quality checks are incomplete."],
            "errors": [{"component": "data_quality", "message": "Both datasets must contain at least one row."}],
            "limitations": ["Empty inputs cannot establish duplicate rates, missingness patterns, or rare-category coverage."],
        }

    # Duplicate rows
    ref_dup_count = int(reference_data.duplicated().sum())
    synth_dup_count = int(synthetic_data.duplicated().sum())
    ref_dup_rate = float(ref_dup_count / len(reference_data))
    synth_dup_rate = float(synth_dup_count / len(synthetic_data))

    # Row-level missingness patterns on shared unique columns
    shared_unique = [
        c for c in reference_data.columns
        if c in synthetic_data.columns
        and list(reference_data.columns).count(c) == 1
        and list(synthetic_data.columns).count(c) == 1
    ]
    pattern_overlap = None
    top_patterns: List[Dict[str, Any]] = []
    if shared_unique:
        ref_sigs = _missingness_signatures(reference_data[shared_unique])
        synth_sigs = _missingness_signatures(synthetic_data[shared_unique])
        all_sigs = set(ref_sigs) | set(synth_sigs)
        # Overlap coefficient / 1 - TVD on missingness patterns
        pattern_tvd = 0.5 * sum(
            abs(ref_sigs.get(s, 0) / len(reference_data) - synth_sigs.get(s, 0) / len(synthetic_data))
            for s in all_sigs
        )
        pattern_overlap = float(1.0 - pattern_tvd)
        ranked = sorted(all_sigs, key=lambda s: -(ref_sigs.get(s, 0) + synth_sigs.get(s, 0)))[:_TOP_MISSING_PATTERNS]
        top_patterns = [
            {
                "missing_columns": list(sig),
                "reference_rate": float(ref_sigs.get(sig, 0) / len(reference_data)),
                "synthetic_rate": float(synth_sigs.get(sig, 0) / len(synthetic_data)),
            }
            for sig in ranked
        ]

    # Per-column invalid / non-finite / constant / all-null / rare-category checks
    invalid_numeric_counts: Dict[str, int] = {}
    constant_columns_ref: List[str] = []
    constant_columns_synth: List[str] = []
    all_null_columns_ref: List[str] = []
    all_null_columns_synth: List[str] = []
    rare_category_summary: Dict[str, Any] = {}

    for col in shared_unique:
        ref_s = reference_data[col]
        synth_s = synthetic_data[col]
        ref_all_null = bool(ref_s.isna().all())
        synth_all_null = bool(synth_s.isna().all())
        if ref_all_null:
            all_null_columns_ref.append(str(col))
        if synth_all_null:
            all_null_columns_synth.append(str(col))
        if not ref_all_null and ref_s.dropna().nunique() == 1:
            constant_columns_ref.append(str(col))
        if not synth_all_null and synth_s.dropna().nunique() == 1:
            constant_columns_synth.append(str(col))

        family = _type_family(ref_s)
        if family == "numeric":
            synth_num = pd.to_numeric(synth_s, errors="coerce")
            coerced_bad = int((synth_num.isna() & synth_s.notna()).sum())
            inf_bad = int(np.isinf(synth_num.to_numpy(dtype=float, na_value=np.nan)).sum())
            invalid_numeric_counts[str(col)] = coerced_bad + inf_bad
        elif family in {"categorical", "boolean"}:
            ref_counts = ref_s.dropna().astype(str).value_counts()
            ref_n_valid = int(ref_counts.sum())
            if ref_n_valid > 0:
                rare_values = {
                    val for val, count in ref_counts.items()
                    if count <= rare_max_count or (count / ref_n_valid) <= rare_max_proportion
                }
                if rare_values:
                    synth_values = set(synth_s.dropna().astype(str).unique())
                    preserved = rare_values & synth_values
                    rare_category_summary[str(col)] = {
                        "rare_reference_count": int(len(rare_values)),
                        "preserved_in_synthetic_count": int(len(preserved)),
                        "preservation_rate": float(len(preserved) / len(rare_values)),
                    }

    warnings = []
    total_invalid = sum(invalid_numeric_counts.values())
    if total_invalid > 0:
        warnings.append(f"Detected {total_invalid} invalid or non-finite numeric value(s) in synthetic data.")
    if synth_dup_rate - ref_dup_rate > 0.05:
        warnings.append(
            f"Synthetic duplicate rate ({synth_dup_rate:.1%}) is substantially higher than reference ({ref_dup_rate:.1%})."
        )
    if constant_columns_synth and len(constant_columns_synth) > len(constant_columns_ref):
        warnings.append(f"Mode collapse indicator: synthetic column(s) became constant: {sorted(set(constant_columns_synth) - set(constant_columns_ref))}.")

    return {
        "status": "COMPLETED",
        "metrics": {
            "duplicates": {
                "reference_duplicate_rows": ref_dup_count,
                "reference_duplicate_rate": ref_dup_rate,
                "synthetic_duplicate_rows": synth_dup_count,
                "synthetic_duplicate_rate": synth_dup_rate,
                "duplicate_rate_difference": float(synth_dup_rate - ref_dup_rate),
            },
            "missingness": {
                "reference_cell_missing_rate": float(reference_data.isna().mean().mean()),
                "synthetic_cell_missing_rate": float(synthetic_data.isna().mean().mean()),
                "missingness_pattern_similarity": pattern_overlap,
                "top_missingness_patterns": top_patterns,
            },
            "invalid_values": {
                "total_invalid_or_non_finite_numeric": int(total_invalid),
                "by_column": invalid_numeric_counts,
            },
            "degenerate_columns": {
                "constant_reference_columns": constant_columns_ref,
                "constant_synthetic_columns": constant_columns_synth,
                "all_null_reference_columns": all_null_columns_ref,
                "all_null_synthetic_columns": all_null_columns_synth,
            },
            "rare_category_preservation": rare_category_summary,
            "schema_valid": bool(schema.get("valid", False)),
            "schema_issue_count": len(schema.get("issues", [])),
        },
        "warnings": warnings,
        "errors": [],
        "configuration": {
            "rare_max_proportion": float(rare_max_proportion),
            "rare_max_count": int(rare_max_count),
        },
        "limitations": [
            "Reference-derived duplicate and missingness comparisons do not verify domain correctness or ground-truth validity.",
            "Rare-category preservation counts exact stringified matches and depends strongly on synthetic sample size.",
            "Co-missingness similarity uses empirical row-level null signatures on shared unique columns only.",
        ],
    }
