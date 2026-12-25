"""Safe, reversible, non-destructive dataset preparation engine.

Design guarantees:
- NEVER overwrites the original DataFrame. Always operates on a deep copy.
- Records every transformation, parameters, affected rows/columns, and reason.
- Supports fit-on-train-only statistics (`fit_stats` / `apply`) so strict
  evaluation never leaks holdout distributions into preprocessing.
- Does NOT automatically delete outliers, rare categories, or legitimate data.
"""

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

from app.tools.provenance import compute_bytes_sha256


@dataclass
class PreparationConfig:
    rename_duplicate_columns: bool = True
    normalize_whitespace_case: bool = False  # Opt-in; never silently alters category labels
    parse_datetime_strings: bool = False     # Opt-in
    convert_numeric_strings: bool = False    # Opt-in
    invalid_numeric_strategy: str = "keep"   # keep | to_nan
    missing_strategy: str = "keep"           # keep | drop_rows | impute_median_mode
    duplicate_strategy: str = "keep"         # keep | drop_exact
    exclude_columns: List[str] = field(default_factory=list)
    cap_outliers_iqr: bool = False           # Opt-in; never silently removes legitimate outliers


def _df_sha256(df) -> str:
    return compute_bytes_sha256(df.to_csv(index=False).encode("utf-8"))


def fit_and_apply_preparation(
    df,
    config: Optional[PreparationConfig] = None,
    *,
    fitted_stats: Optional[Dict[str, Any]] = None,
) -> Tuple[Any, Dict[str, Any], Dict[str, Any]]:
    """Apply configured transformations to a COPY of `df`.

    Returns `(prepared_df, manifest, stats)`. Pass the returned `stats` when
    transforming a validation/holdout partition so imputation values and IQR
    fences are fit exclusively on the training partition (zero leakage).
    """
    import numpy as np
    import pandas as pd

    cfg = config or PreparationConfig()
    original_sha = _df_sha256(df)
    original_shape = [int(len(df)), int(len(df.columns))]
    prepared = df.copy(deep=True)
    steps: List[Dict[str, Any]] = []
    stats: Dict[str, Any] = dict(fitted_stats) if fitted_stats is not None else {
        "imputation": {},
        "outlier_fences": {},
    }
    fit_mode = fitted_stats is None

    def record(name, columns, params, rows_affected, cols_affected, reason, review=False):
        steps.append({
            "step_name": name,
            "columns": [str(c) for c in columns],
            "parameters": params,
            "rows_affected": int(rows_affected),
            "columns_affected": int(cols_affected),
            "reason": reason,
            "requires_user_review": bool(review),
        })

    # 1. Rename duplicate columns (preserving order)
    if cfg.rename_duplicate_columns and prepared.columns.duplicated().any():
        seen: Dict[str, int] = {}
        new_cols = []
        renamed = []
        for col in prepared.columns:
            base = str(col)
            count = seen.get(base, 0)
            if count == 0:
                new_cols.append(base)
            else:
                new_name = f"{base}_{count}"
                new_cols.append(new_name)
                renamed.append(f"{base}->{new_name}")
            seen[base] = count + 1
        prepared.columns = new_cols
        record(
            "rename_duplicate_columns", renamed, {}, 0, len(renamed),
            "Duplicate labels prevent unambiguous schema/evaluation alignment.", review=True,
        )

    # 2. Optional explicit column exclusion (e.g. direct identifiers)
    if cfg.exclude_columns:
        drop_cols = [c for c in cfg.exclude_columns if c in prepared.columns]
        if drop_cols:
            prepared = prepared.drop(columns=drop_cols)
            record(
                "exclude_columns", drop_cols, {"exclude_columns": drop_cols},
                0, len(drop_cols), "Explicitly excluded by user configuration (e.g. identifier column).", review=True,
            )

    # 3. Optional whitespace/case normalization on object/string columns
    if cfg.normalize_whitespace_case:
        changed_cols = []
        total_cells = 0
        for col in prepared.columns:
            if pd.api.types.is_object_dtype(prepared[col].dtype) or pd.api.types.is_string_dtype(prepared[col].dtype):
                before = prepared[col].copy()
                mask = prepared[col].notna()
                prepared.loc[mask, col] = prepared.loc[mask, col].astype(str).str.strip().str.lower()
                diff = int(((before != prepared[col]) & mask).sum())
                if diff > 0:
                    changed_cols.append(col)
                    total_cells += diff
        if changed_cols:
            record(
                "normalize_whitespace_case", changed_cols, {"strip": True, "lower": True},
                total_cells, len(changed_cols),
                "Normalized whitespace and casing to merge inconsistent category spellings.", review=True,
            )

    # 4. Optional numeric-string conversion
    if cfg.convert_numeric_strings:
        converted = []
        for col in prepared.columns:
            if pd.api.types.is_object_dtype(prepared[col].dtype) or pd.api.types.is_string_dtype(prepared[col].dtype):
                non_null = prepared[col].dropna()
                if not non_null.empty:
                    parsed = pd.to_numeric(non_null, errors="coerce")
                    if parsed.notna().mean() > 0.9:
                        prepared[col] = pd.to_numeric(prepared[col], errors="coerce")
                        converted.append(col)
        if converted:
            record(
                "convert_numeric_strings", converted, {"threshold_ratio": 0.9},
                0, len(converted), "Converted predominantly numeric text columns to numeric dtype.", review=True,
            )

    # 5. Optional datetime parsing
    if cfg.parse_datetime_strings:
        parsed_cols = []
        for col in prepared.columns:
            if pd.api.types.is_object_dtype(prepared[col].dtype) or pd.api.types.is_string_dtype(prepared[col].dtype):
                non_null = prepared[col].dropna()
                if not non_null.empty:
                    dt = pd.to_datetime(non_null, errors="coerce", format="mixed")
                    if dt.notna().mean() > 0.85:
                        prepared[col] = pd.to_datetime(prepared[col], errors="coerce", format="mixed")
                        parsed_cols.append(col)
        if parsed_cols:
            record(
                "parse_datetime_strings", parsed_cols, {"format": "mixed"},
                0, len(parsed_cols), "Parsed string timestamp columns into datetime dtype.", review=True,
            )

    # 6. Invalid numeric handling (Inf/-Inf -> NaN)
    if cfg.invalid_numeric_strategy == "to_nan":
        affected_cols = []
        affected_cells = 0
        for col in prepared.columns:
            if pd.api.types.is_numeric_dtype(prepared[col].dtype) and not pd.api.types.is_bool_dtype(prepared[col].dtype):
                arr = prepared[col].to_numpy(dtype=float, na_value=np.nan)
                inf_mask = np.isinf(arr)
                count = int(inf_mask.sum())
                if count > 0:
                    prepared[col] = prepared[col].replace([np.inf, -np.inf], np.nan)
                    affected_cols.append(col)
                    affected_cells += count
        if affected_cols:
            record(
                "invalid_numeric_to_nan", affected_cols, {"strategy": "to_nan"},
                affected_cells, len(affected_cols),
                "Replaced non-finite numeric values (Inf/-Inf) with NaN.", review=True,
            )

    # 7. Missing-value handling (fit statistics ONLY on training split when supplied)
    if cfg.missing_strategy == "drop_rows":
        before = len(prepared)
        prepared = prepared.dropna().reset_index(drop=True)
        dropped = before - len(prepared)
        if dropped > 0:
            record(
                "drop_missing_rows", list(prepared.columns), {"strategy": "drop_rows"},
                dropped, len(prepared.columns),
                "Dropped rows containing missing values per explicit user setting.", review=True,
            )
    elif cfg.missing_strategy == "impute_median_mode":
        imputed_cols = []
        total_imputed = 0
        for col in prepared.columns:
            n_missing = int(prepared[col].isna().sum())
            if n_missing == 0:
                continue
            if fit_mode:
                non_null = prepared[col].dropna()
                if non_null.empty:
                    continue
                if pd.api.types.is_numeric_dtype(prepared[col].dtype) and not pd.api.types.is_bool_dtype(prepared[col].dtype):
                    fill_value = float(non_null.median())
                else:
                    fill_value = non_null.mode().iloc[0]
                stats["imputation"][str(col)] = fill_value
            else:
                if str(col) not in stats["imputation"]:
                    continue
                fill_value = stats["imputation"][str(col)]
            prepared[col] = prepared[col].fillna(fill_value)
            imputed_cols.append(col)
            total_imputed += n_missing
        if imputed_cols:
            record(
                "impute_median_mode", imputed_cols,
                {"fit_scope": "training_only" if not fit_mode else "current_frame", "strategy": "median/mode"},
                total_imputed, len(imputed_cols),
                "Imputed missing values with column median (numeric) or mode (categorical).", review=True,
            )

    # 8. Optional duplicate handling
    if cfg.duplicate_strategy == "drop_exact":
        before = len(prepared)
        prepared = prepared.drop_duplicates().reset_index(drop=True)
        dropped = before - len(prepared)
        if dropped > 0:
            record(
                "drop_exact_duplicates", list(prepared.columns), {"strategy": "drop_exact"},
                dropped, len(prepared.columns),
                "Removed exact duplicate rows per explicit user setting.", review=True,
            )

    # 9. Optional IQR outlier capping (off by default — never silently drops outliers!)
    if cfg.cap_outliers_iqr:
        capped_cols = []
        capped_cells = 0
        for col in prepared.columns:
            if pd.api.types.is_numeric_dtype(prepared[col].dtype) and not pd.api.types.is_bool_dtype(prepared[col].dtype):
                if fit_mode:
                    valid = prepared[col].dropna().to_numpy(dtype=float)
                    if len(valid) < 4:
                        continue
                    q25, q75 = np.quantile(valid, [0.25, 0.75])
                    iqr = float(q75 - q25)
                    if iqr == 0:
                        continue
                    low, high = float(q25 - 1.5 * iqr), float(q75 + 1.5 * iqr)
                    stats["outlier_fences"][str(col)] = {"low": low, "high": high}
                else:
                    fence = stats["outlier_fences"].get(str(col))
                    if not fence:
                        continue
                    low, high = fence["low"], fence["high"]
                mask_low = prepared[col] < low
                mask_high = prepared[col] > high
                changed = int((mask_low | mask_high).sum())
                if changed > 0:
                    prepared[col] = prepared[col].clip(lower=low, upper=high)
                    capped_cols.append(col)
                    capped_cells += changed
        if capped_cols:
            record(
                "cap_outliers_iqr", capped_cols, {"method": "IQR_1.5x_clip"},
                capped_cells, len(capped_cols),
                "Clipped extreme numeric values to IQR 1.5x fences without deleting rows.", review=True,
            )

    manifest = {
        "original_sha256": original_sha,
        "prepared_sha256": _df_sha256(prepared),
        "original_shape": original_shape,
        "prepared_shape": [int(len(prepared)), int(len(prepared.columns))],
        "original_mutated": False,
        "fit_scope": "applied_from_training_stats" if not fit_mode else "fit_on_input_frame",
        "configuration": asdict(cfg),
        "transformation_count": len(steps),
        "requires_user_review": any(s["requires_user_review"] for s in steps),
        "transformations": steps,
    }
    return prepared, manifest, stats
