"""Comprehensive dataset intelligence profiler (structural, quality, statistical).

Never mutates or cleans the input DataFrame. Every metric includes actual
measurements, limitations, and plain-language interpretation. Unsupported data
types are flagged explicitly instead of producing meaningless statistics.
"""

from collections import Counter
import re
from typing import Any, Dict, List, Optional


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _infer_semantic_type(series) -> str:
    import pandas as pd

    if pd.api.types.is_bool_dtype(series.dtype):
        return "boolean"
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return "datetime"
    if pd.api.types.is_numeric_dtype(series.dtype):
        return "integer" if pd.api.types.is_integer_dtype(series.dtype) else "float"

    non_null = series.dropna().astype(str)
    if non_null.empty:
        return "empty"
    sample = non_null.head(200)
    if sample.map(lambda v: bool(_EMAIL_RE.match(v.strip()))).mean() > 0.8:
        return "email"
    if sample.map(lambda v: bool(_UUID_RE.match(v.strip()))).mean() > 0.8:
        return "uuid"
    numeric_parsed = pd.to_numeric(sample, errors="coerce")
    if numeric_parsed.notna().mean() > 0.9:
        return "numeric_string"
    dt_parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
    if dt_parsed.notna().mean() > 0.85:
        return "datetime_string"
    return "categorical_or_text"


def _detect_identifier_candidate(name: str, series, total_rows: int, semantic_type: str) -> Optional[str]:
    if total_rows < 5:
        return None
    non_null = series.dropna()
    if non_null.empty:
        return None
    unique_ratio = non_null.nunique() / len(non_null)
    lower_name = str(name).lower()
    if semantic_type in {"email", "uuid"} and unique_ratio >= 0.9:
        return f"Semantic type '{semantic_type}' with {unique_ratio:.0%} unique values."
    if unique_ratio == 1.0 and (
        lower_name in {"id", "uuid", "guid", "user_id", "customer_id", "row_id", "index"}
        or lower_name.endswith("_id")
    ):
        return "Column name suggests identifier and 100% of non-null values are unique."
    return None


def profile_dataset_intelligence(
    df,
    *,
    target_column: Optional[str] = None,
    task_type: Optional[str] = None,
) -> Dict[str, Any]:
    """Produce structural, data-quality, and statistical intelligence for a DataFrame."""
    import numpy as np
    import pandas as pd

    total_rows = int(len(df))
    total_cols = int(len(df.columns))
    col_counts = Counter(str(c) for c in df.columns)
    duplicate_column_names = sorted(name for name, count in col_counts.items() if count > 1)

    duplicate_rows = int(df.duplicated().sum()) if total_rows > 0 and not duplicate_column_names else 0
    duplicate_rate = float(duplicate_rows / total_rows) if total_rows > 0 else 0.0

    # Row-level missingness patterns
    missing_patterns: List[Dict[str, Any]] = []
    if total_rows > 0 and total_cols > 0 and not duplicate_column_names:
        null_matrix = df.isna().to_numpy(dtype=bool)
        col_names = [str(c) for c in df.columns]
        sigs: Counter = Counter()
        for row in null_matrix:
            sigs[tuple(col_names[i] for i, is_null in enumerate(row) if is_null)] += 1
        for sig, count in sigs.most_common(10):
            missing_patterns.append({
                "missing_columns": list(sig),
                "row_count": int(count),
                "proportion": float(count / total_rows),
            })

    columns_profile: Dict[str, Dict[str, Any]] = {}
    potential_identifiers: List[Dict[str, str]] = []
    high_cardinality_columns: List[str] = []
    constant_columns: List[str] = []
    near_constant_columns: List[str] = []
    type_inconsistencies: List[Dict[str, Any]] = []
    inconsistent_categories: List[Dict[str, Any]] = []
    rare_category_columns: Dict[str, int] = {}
    outlier_summary: Dict[str, Dict[str, Any]] = {}
    invalid_numeric_columns: Dict[str, int] = {}
    datetime_validity: Dict[str, Dict[str, Any]] = {}

    numeric_cols_for_corr = []

    for idx, col in enumerate(df.columns):
        col_name = str(col)
        if col_counts[col_name] > 1:
            columns_profile[f"{col_name}__pos_{idx}"] = {
                "column": col_name,
                "position": idx,
                "status": "AMBIGUOUS_DUPLICATE_NAME",
                "interpretation": "Duplicate column label prevents unambiguous name-based profiling.",
            }
            continue

        s = df.iloc[:, idx]
        missing_count = int(s.isna().sum())
        missing_rate = float(missing_count / total_rows) if total_rows > 0 else 0.0
        non_null = s.dropna()
        unique_count = int(non_null.nunique()) if not non_null.empty else 0
        unique_ratio = float(unique_count / len(non_null)) if not non_null.empty else 0.0
        semantic = _infer_semantic_type(s)

        col_info: Dict[str, Any] = {
            "column": col_name,
            "dtype": str(s.dtype),
            "semantic_type": semantic,
            "missing_count": missing_count,
            "missing_rate": missing_rate,
            "unique_count": unique_count,
            "unique_ratio": unique_ratio,
            "is_all_null": bool(total_rows > 0 and missing_count == total_rows),
            "is_constant": bool(unique_count == 1),
            "statistics": {},
            "interpretation": "",
        }

        if unique_count == 1:
            constant_columns.append(col_name)
        elif not non_null.empty:
            top_share = float(non_null.value_counts(normalize=True).iloc[0])
            if top_share >= 0.95:
                near_constant_columns.append(col_name)

        id_reason = _detect_identifier_candidate(col_name, s, total_rows, semantic)
        if id_reason:
            potential_identifiers.append({"column": col_name, "reason": id_reason})

        if semantic in {"categorical_or_text", "email", "uuid", "numeric_string", "datetime_string"}:
            if unique_count > 50 or (total_rows >= 20 and unique_ratio > 0.5):
                high_cardinality_columns.append(col_name)

        if semantic == "numeric_string":
            type_inconsistencies.append({
                "column": col_name,
                "dtype": str(s.dtype),
                "issue": "Numeric values stored as text/object.",
            })
        elif semantic == "datetime_string":
            type_inconsistencies.append({
                "column": col_name,
                "dtype": str(s.dtype),
                "issue": "Timestamps stored as text/object.",
            })
            parsed_dt = pd.to_datetime(non_null, errors="coerce", format="mixed")
            datetime_validity[col_name] = {
                "valid_count": int(parsed_dt.notna().sum()),
                "invalid_count": int(parsed_dt.isna().sum()),
                "min": str(parsed_dt.min()) if parsed_dt.notna().any() else None,
                "max": str(parsed_dt.max()) if parsed_dt.notna().any() else None,
            }

        # Type-appropriate statistics
        if pd.api.types.is_numeric_dtype(s.dtype) and not pd.api.types.is_bool_dtype(s.dtype):
            arr = pd.to_numeric(s, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
            non_finite_count = int(np.isinf(arr).sum())
            coerced_invalid = int((pd.to_numeric(s, errors="coerce").isna() & s.notna()).sum())
            if non_finite_count + coerced_invalid > 0:
                invalid_numeric_columns[col_name] = non_finite_count + coerced_invalid

            valid = arr[np.isfinite(arr)]
            if len(valid) > 0:
                numeric_cols_for_corr.append(col_name)
                q25, q50, q75 = np.quantile(valid, [0.25, 0.5, 0.75])
                iqr = float(q75 - q25)
                low_fence = float(q25 - 1.5 * iqr)
                high_fence = float(q75 + 1.5 * iqr)
                outliers = int(np.sum((valid < low_fence) | (valid > high_fence))) if iqr > 0 else 0
                if outliers > 0:
                    outlier_summary[col_name] = {
                        "count": outliers,
                        "rate": float(outliers / len(valid)),
                        "lower_fence": low_fence,
                        "upper_fence": high_fence,
                        "method": "IQR_1.5x",
                    }
                skew = float(pd.Series(valid).skew()) if len(valid) > 2 else None
                col_info["statistics"] = {
                    "mean": float(np.mean(valid)),
                    "median": float(q50),
                    "std": float(np.std(valid, ddof=1)) if len(valid) > 1 else None,
                    "min": float(np.min(valid)),
                    "max": float(np.max(valid)),
                    "q05": float(np.quantile(valid, 0.05)),
                    "q25": float(q25),
                    "q75": float(q75),
                    "q95": float(np.quantile(valid, 0.95)),
                    "skewness": skew if (skew is not None and np.isfinite(skew)) else None,
                    "outlier_count_iqr": outliers,
                    "non_finite_count": non_finite_count,
                }
                col_info["interpretation"] = (
                    f"Numeric column (mean={np.mean(valid):.3g}, std={(np.std(valid, ddof=1) if len(valid) > 1 else 0):.3g}, "
                    f"{outliers} IQR outlier(s), {missing_rate:.1%} missing)."
                )
            else:
                col_info["interpretation"] = "Numeric column contains no finite observations."
        elif pd.api.types.is_datetime64_any_dtype(s.dtype):
            datetime_validity[col_name] = {
                "valid_count": int(non_null.notna().sum()),
                "invalid_count": 0,
                "min": str(non_null.min()) if not non_null.empty else None,
                "max": str(non_null.max()) if not non_null.empty else None,
            }
            col_info["statistics"] = datetime_validity[col_name]
            col_info["interpretation"] = f"Datetime column spanning {datetime_validity[col_name]['min']} to {datetime_validity[col_name]['max']}."
        elif not non_null.empty:
            str_vals = non_null.astype(str)
            vc = str_vals.value_counts()
            n_valid = int(len(str_vals))
            rare_count = int(sum(1 for c in vc.values if c <= 5 or (c / n_valid) <= 0.05))
            if rare_count > 0:
                rare_category_columns[col_name] = rare_count
            # Whitespace/case inconsistency check
            canonical_groups: Dict[str, set] = {}
            for raw in vc.index[:500]:
                norm = raw.strip().lower()
                canonical_groups.setdefault(norm, set()).add(raw)
            conflicts = [sorted(v) for v in canonical_groups.values() if len(v) > 1]
            if conflicts:
                inconsistent_categories.append({
                    "column": col_name,
                    "conflict_examples": conflicts[:5],
                    "conflict_group_count": len(conflicts),
                })
            col_info["statistics"] = {
                "top_categories": {str(k): int(v) for k, v in vc.head(10).items()},
                "rare_category_count": rare_count,
                "inconsistent_case_whitespace_groups": len(conflicts),
            }
            col_info["interpretation"] = (
                f"Categorical/text column ({unique_count} unique values, {rare_count} rare, {missing_rate:.1%} missing)."
            )
        else:
            col_info["interpretation"] = "All values are missing."

        columns_profile[col_name] = col_info

    # Numeric correlation matrix (Pearson)
    correlations: List[Dict[str, Any]] = []
    if len(numeric_cols_for_corr) >= 2 and not duplicate_column_names:
        num_df = df[numeric_cols_for_corr].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
        corr_matrix = num_df.corr(method="pearson")
        cols_list = list(corr_matrix.columns)
        for i in range(len(cols_list)):
            for j in range(i + 1, len(cols_list)):
                val = corr_matrix.iloc[i, j]
                if pd.notna(val):
                    correlations.append({
                        "columns": [cols_list[i], cols_list[j]],
                        "pearson_r": float(val),
                    })
        correlations.sort(key=lambda item: -abs(item["pearson_r"]))

    # Target analysis & potential target leakage warnings
    class_imbalance = None
    leakage_warnings: List[Dict[str, Any]] = []
    if target_column and target_column in df.columns and not duplicate_column_names:
        target_s = df[target_column].dropna()
        if not target_s.empty:
            if task_type == "classification" or not pd.api.types.is_numeric_dtype(df[target_column].dtype):
                vc = target_s.astype(str).value_counts()
                ratio = float(vc.iloc[0] / vc.iloc[-1]) if len(vc) > 1 and vc.iloc[-1] > 0 else None
                class_imbalance = {
                    "target_column": target_column,
                    "class_count": int(len(vc)),
                    "counts": {str(k): int(v) for k, v in vc.head(20).items()},
                    "majority_to_minority_ratio": ratio,
                    "is_imbalanced": bool(ratio is not None and ratio >= 5.0),
                    "interpretation": (
                        f"Class imbalance ratio {ratio:.1f}:1 — use stratified splits and PR-AUC / weighted F1 rather than accuracy alone."
                        if ratio is not None and ratio >= 5.0
                        else "Target classes are reasonably balanced (or single-class)."
                    ),
                }
            # Leakage heuristic: near-perfect correlation or 1-to-1 functional mapping
            for item in correlations:
                if target_column in item["columns"] and abs(item["pearson_r"]) >= 0.98:
                    other = item["columns"][1] if item["columns"][0] == target_column else item["columns"][0]
                    leakage_warnings.append({
                        "feature": other,
                        "signal": f"pearson_r={item['pearson_r']:.4f}",
                        "reason": "Near-perfect linear correlation with target may indicate direct target leakage.",
                    })
            for col in df.columns:
                if str(col) == target_column:
                    continue
                pair = df[[col, target_column]].dropna()
                if len(pair) >= 20 and pair[col].nunique() > 1 and pair[col].nunique() < len(pair) * 0.9:
                    max_targets_per_val = pair.groupby(col)[target_column].nunique().max()
                    if max_targets_per_val == 1 and pair[target_column].nunique() > 1:
                        leakage_warnings.append({
                            "feature": str(col),
                            "signal": "deterministic_mapping",
                            "reason": "Feature uniquely determines target value on observed rows; verify for target leakage.",
                        })

    return {
        "summary": {
            "row_count": total_rows,
            "column_count": total_cols,
            "duplicate_column_names": duplicate_column_names,
            "duplicate_rows": duplicate_rows,
            "duplicate_rate": duplicate_rate,
            "total_missing_cells": int(df.isna().sum().sum()),
            "overall_missing_rate": float(df.isna().mean().mean()) if total_rows > 0 and total_cols > 0 else 0.0,
            "potential_identifier_count": len(potential_identifiers),
            "high_cardinality_column_count": len(high_cardinality_columns),
            "constant_column_count": len(constant_columns),
            "near_constant_column_count": len(near_constant_columns),
            "inconsistent_category_column_count": len(inconsistent_categories),
            "invalid_numeric_column_count": len(invalid_numeric_columns),
            "leakage_warning_count": len(leakage_warnings),
        },
        "columns": columns_profile,
        "missingness_patterns": missing_patterns,
        "potential_identifiers": potential_identifiers,
        "high_cardinality_columns": high_cardinality_columns,
        "constant_columns": constant_columns,
        "near_constant_columns": near_constant_columns,
        "type_inconsistencies": type_inconsistencies,
        "inconsistent_categories": inconsistent_categories,
        "rare_category_columns": rare_category_columns,
        "outliers": outlier_summary,
        "invalid_numeric_columns": invalid_numeric_columns,
        "datetime_validity": datetime_validity,
        "correlations": correlations[:30],
        "class_imbalance": class_imbalance,
        "leakage_warnings": leakage_warnings,
        "limitations": [
            "Outlier counts use the IQR 1.5x heuristic and do not prove data errors; legitimate extreme values are never deleted automatically.",
            "Target leakage heuristics flag strong statistical signals only; domain review is required to confirm actual leakage.",
            "Identifier detection uses name and uniqueness heuristics and cannot guarantee PII discovery.",
        ],
    }
