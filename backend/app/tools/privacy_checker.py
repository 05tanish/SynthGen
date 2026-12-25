"""Empirical privacy-risk indicators (NOT formal privacy guarantees).

Important terminology distinction:
- This module reports empirical disclosure-risk indicators and optional
  quasi-identifier attribute-inference diagnostics.
- It does NOT implement differential privacy, k-anonymity, l-diversity, or
  any formal privacy guarantee.
- BLAKE2b digests are used strictly as canonical exact-equality keys for
  matching/deduplication; hashing is NOT anonymization or proof of privacy.
"""

from collections import Counter
from decimal import Decimal, InvalidOperation
import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple


_HISTOGRAM_BINS = 10


def _is_null(value) -> bool:
    import pandas as pd

    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _is_numeric_missing(value) -> bool:
    import numpy as np

    if _is_null(value):
        return True
    if isinstance(value, bool):
        return False
    try:
        return not bool(np.isfinite(float(value)))
    except (TypeError, ValueError):
        return True


def _scalar_token(value, family: str) -> str:
    import math

    if _is_null(value):
        return "<MISSING>"
    if family == "boolean" or isinstance(value, bool):
        return f"boolean:{bool(value)}"
    if family == "numeric":
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return f"non_numeric:{type(value).__qualname__}:{value!r}"
        if not math.isfinite(numeric):
            return f"non_finite:{'inf' if numeric > 0 else '-inf'}"
        try:
            normalized = Decimal(str(value)).normalize()
            # Normalize -0 to 0 so numeric zeros always match.
            if normalized == 0:
                normalized = Decimal(0)
            return f"numeric:{normalized}"
        except (InvalidOperation, ValueError):
            return f"numeric:{numeric!r}"
    if family == "datetime":
        import pandas as pd

        try:
            ts = pd.to_datetime(value, utc=True, errors="raise")
            return f"datetime:{ts.isoformat()}"
        except (TypeError, ValueError):
            return f"datetime_raw:{value!r}"
    return f"{type(value).__module__}.{type(value).__qualname__}:{value!r}"


def _row_keys(frame, columns, families) -> List[str]:
    keys = []
    for row in range(len(frame)):
        canonical_values = [
            _scalar_token(frame.iloc[row, col_index], families[column])
            for col_index, column in enumerate(columns)
        ]
        payload = json.dumps(canonical_values, ensure_ascii=False, separators=(",", ":"))
        keys.append(hashlib.blake2b(payload.encode("utf-8"), digest_size=20).hexdigest())
    return keys


def _sample_positions(length: int, limit: int, seed: int):
    import numpy as np

    if length <= limit:
        return np.arange(length, dtype=int)
    return np.sort(np.random.default_rng(seed).choice(length, size=limit, replace=False))


def _resolve_feature_family(series, base_family: str) -> str:
    import pandas as pd

    if pd.api.types.is_bool_dtype(series.dtype):
        return "boolean"
    return base_family


def _prepare_feature_arrays(real, synthetic, columns, families, real_positions, synth_positions):
    """Precompute canonical arrays and reference-sample numeric ranges once."""
    import numpy as np
    import pandas as pd

    real_prepared = []
    synth_prepared = []
    numeric_ranges: Dict[str, float] = {}
    datetime_ranges_seconds: Dict[str, float] = {}

    for column in columns:
        family = families[column]
        r_raw = real.iloc[real_positions][column].to_numpy(dtype=object)
        s_raw = synthetic.iloc[synth_positions][column].to_numpy(dtype=object)

        if family == "numeric":
            r_null = np.asarray([_is_numeric_missing(v) for v in r_raw], dtype=bool)
            s_null = np.asarray([_is_numeric_missing(v) for v in s_raw], dtype=bool)
            r_num = np.asarray([0.0 if m else float(v) for v, m in zip(r_raw, r_null)], dtype=float)
            s_num = np.asarray([0.0 if m else float(v) for v, m in zip(s_raw, s_null)], dtype=float)
            valid = r_num[~r_null]
            span = float(np.max(valid) - np.min(valid)) if len(valid) else 0.0
            numeric_ranges[column] = span
            real_prepared.append(("numeric", r_num, r_null, span))
            synth_prepared.append(("numeric", s_num, s_null, span))
        elif family == "datetime":
            r_ts = pd.to_datetime(r_raw, utc=True, errors="coerce")
            s_ts = pd.to_datetime(s_raw, utc=True, errors="coerce")
            r_null = np.asarray(r_ts.isna(), dtype=bool)
            s_null = np.asarray(s_ts.isna(), dtype=bool)
            r_sec = np.where(r_null, 0.0, r_ts.astype("int64").to_numpy(dtype=float) / 1e9)
            s_sec = np.where(s_null, 0.0, s_ts.astype("int64").to_numpy(dtype=float) / 1e9)
            valid = r_sec[~r_null]
            span = float(np.max(valid) - np.min(valid)) if len(valid) else 0.0
            datetime_ranges_seconds[column] = span
            real_prepared.append(("numeric", r_sec, r_null, span))
            synth_prepared.append(("numeric", s_sec, s_null, span))
        elif family in {"categorical", "boolean"}:
            r_tok = np.asarray([_scalar_token(v, family) for v in r_raw], dtype=object)
            s_tok = np.asarray([_scalar_token(v, family) for v in s_raw], dtype=object)
            r_null = np.asarray([_is_null(v) for v in r_raw], dtype=bool)
            s_null = np.asarray([_is_null(v) for v in s_raw], dtype=bool)
            real_prepared.append(("categorical", r_tok, r_null, 1.0))
            synth_prepared.append(("categorical", s_tok, s_null, 1.0))
        else:
            # Unsupported type family: skipped explicitly from distance average.
            real_prepared.append(("unsupported", None, None, None))
            synth_prepared.append(("unsupported", None, None, None))

    return real_prepared, synth_prepared, numeric_ranges, datetime_ranges_seconds


def _gower_nearest_distances(
    real,
    synthetic,
    columns,
    families,
    real_positions,
    synth_positions,
    batch_size: int,
    *,
    exclude_self_positions: bool = False,
) -> Tuple[Any, Dict[str, float]]:
    """Compute TRUE complete-record Gower-style nearest-neighbor distances.

    For every (synthetic_row i, reference_row j) pair in a chunk:
      d(i, j) = sum_{f in valid_features} d_f(i, j) / |valid_features|
    Then:
      nn_distance(i) = min_j d(i, j)

    This strictly prevents mixing feature-wise minima from different reference
    rows into a fictitious nearest neighbor.

    Per-feature distance d_f(i, j):
      - Numeric / datetime: min(|x_i - x_j| / ref_sample_range, 1.0); if
        ref_sample_range == 0, 0.0 when equal and 1.0 when different.
      - Categorical / boolean: 0.0 if identical typed token, else 1.0.
      - Missing values: 0.0 if both missing (or non-finite for numeric), 1.0 if
        only one side is missing.
    """
    import numpy as np

    real_prepared, synth_prepared, numeric_ranges, _ = _prepare_feature_arrays(
        real, synthetic, columns, families, real_positions, synth_positions
    )
    active_feature_count = sum(1 for item in real_prepared if item[0] != "unsupported")
    n_real = len(real_positions)
    n_synth = len(synth_positions)

    if n_real == 0 or n_synth == 0 or active_feature_count == 0:
        return np.full(n_synth, np.nan, dtype=float), numeric_ranges

    minima = np.full(n_synth, np.inf, dtype=float)
    for start in range(0, n_synth, batch_size):
        stop = min(start + batch_size, n_synth)
        batch_len = stop - start
        pair_distance_sum = np.zeros((batch_len, n_real), dtype=float)

        for r_item, s_item in zip(real_prepared, synth_prepared):
            kind, r_arr, r_null, span = r_item
            _, s_arr, s_null, _ = s_item
            if kind == "unsupported":
                continue

            s_slice = s_arr[start:stop]
            s_null_slice = s_null[start:stop]
            if kind == "numeric":
                if span == 0.0:
                    diff = (s_slice[:, None] != r_arr[None, :]).astype(float)
                else:
                    diff = np.minimum(np.abs(s_slice[:, None] - r_arr[None, :]) / span, 1.0)
                diff = np.where(s_null_slice[:, None] == r_null[None, :], diff, 1.0)
                diff = np.where(s_null_slice[:, None] & r_null[None, :], 0.0, diff)
            else:
                diff = (s_slice[:, None] != r_arr[None, :]).astype(float)
                diff = np.where(s_null_slice[:, None] == r_null[None, :], diff, 1.0)
                diff = np.where(s_null_slice[:, None] & r_null[None, :], 0.0, diff)

            pair_distance_sum += diff

        pair_distances = pair_distance_sum / active_feature_count
        if exclude_self_positions and n_real > 1:
            # Used for leave-one-out reference baseline DCR.
            row_idx = np.arange(start, stop)
            pair_distances[np.arange(batch_len), row_idx] = np.inf

        minima[start:stop] = pair_distances.min(axis=1)

    return minima, numeric_ranges


def _distance_histogram(distances, bins: int = _HISTOGRAM_BINS) -> List[Dict[str, Any]]:
    import numpy as np

    finite = distances[np.isfinite(distances)]
    if not len(finite):
        return []
    edges = np.linspace(0.0, 1.0, bins + 1)
    counts, _ = np.histogram(np.clip(finite, 0.0, 1.0), bins=edges)
    return [
        {
            "bin_start": round(float(edges[i]), 4),
            "bin_end": round(float(edges[i + 1]), 4),
            "label": f"{edges[i]:.1f}-{edges[i + 1]:.1f}",
            "count": int(counts[i]),
            "proportion": float(counts[i] / len(finite)),
        }
        for i in range(bins)
    ]


def _attribute_disclosure_indicator(
    real_aligned,
    synthetic_aligned,
    quasi_identifiers: Optional[List[str]],
    sensitive_attributes: Optional[List[str]],
    families: Dict[str, str],
) -> Dict[str, Any]:
    """Optional empirical quasi-identifier -> sensitive attribute disclosure indicator.

    Measures whether synthetic records sharing a quasi-identifier tuple with a
    reference record reveal its exact sensitive-attribute values more often than
    the marginal majority baseline of the reference table. Not a formal attack
    bound or anonymity guarantee.
    """
    if not quasi_identifiers or not sensitive_attributes:
        return {
            "status": "SKIPPED",
            "reason": "quasi_identifiers and sensitive_attributes were not explicitly configured.",
        }
    missing_qi = [c for c in quasi_identifiers if c not in real_aligned.columns]
    missing_sa = [c for c in sensitive_attributes if c not in real_aligned.columns]
    if missing_qi or missing_sa:
        return {
            "status": "INCOMPLETE",
            "reason": "Configured quasi_identifiers or sensitive_attributes are missing from table.",
            "missing_quasi_identifiers": missing_qi,
            "missing_sensitive_attributes": missing_sa,
        }

    synth_qi_keys = _row_keys(synthetic_aligned[quasi_identifiers], quasi_identifiers, families)
    real_qi_keys = _row_keys(real_aligned[quasi_identifiers], quasi_identifiers, families)
    synth_sa_keys = _row_keys(synthetic_aligned[sensitive_attributes], sensitive_attributes, families)
    real_sa_keys = _row_keys(real_aligned[sensitive_attributes], sensitive_attributes, families)

    synth_groups: Dict[str, Counter] = {}
    for qi, sa in zip(synth_qi_keys, synth_sa_keys):
        synth_groups.setdefault(qi, Counter())[sa] += 1

    baseline_sa_counts = Counter(real_sa_keys)
    majority_sa = baseline_sa_counts.most_common(1)[0][0]
    majority_accuracy = baseline_sa_counts[majority_sa] / len(real_sa_keys)

    matched = 0
    correct = 0
    for qi, true_sa in zip(real_qi_keys, real_sa_keys):
        if qi in synth_groups:
            matched += 1
            predicted_sa = synth_groups[qi].most_common(1)[0][0]
            if predicted_sa == true_sa:
                correct += 1

    inference_accuracy = (correct / matched) if matched else None
    return {
        "status": "COMPLETED",
        "quasi_identifiers": [str(c) for c in quasi_identifiers],
        "sensitive_attributes": [str(c) for c in sensitive_attributes],
        "reference_rows_with_matching_qi_in_synthetic": int(matched),
        "reference_qi_coverage_rate": float(matched / len(real_qi_keys)),
        "exact_sensitive_prediction_accuracy_on_matched": inference_accuracy,
        "reference_majority_baseline_accuracy": float(majority_accuracy),
        "lift_over_majority_baseline": (
            float(inference_accuracy - majority_accuracy)
            if inference_accuracy is not None else None
        ),
        "interpretation": (
            "Measures empirical accuracy of predicting reference sensitive values from the modal synthetic "
            "value sharing the same quasi-identifier tuple. Positive lift over the majority baseline is a "
            "risk indicator, not a formal disclosure probability."
        ),
    }


def evaluate_privacy_risk(
    real_data,
    synthetic_data,
    *,
    sample_size: int = 1000,
    random_seed: int = 42,
    batch_size: int = 64,
    rare_record_max_count: int = 1,
    quasi_identifiers: Optional[List[str]] = None,
    sensitive_attributes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Report empirical privacy-risk indicators using complete-record distances.

    The Gower-style distance is computed across ALL compatible features for each
    (synthetic_row, reference_row) pair before taking the minimum across
    reference rows. It is strictly in [0, 1].
    """
    import numpy as np
    from app.tools.schema_evaluator import _type_family

    if sample_size < 1 or batch_size < 1:
        raise ValueError("sample_size and batch_size must be positive integers")
    if rare_record_max_count < 1:
        raise ValueError("rare_record_max_count must be a positive integer")

    duplicate_real = real_data.columns.duplicated().any()
    duplicate_synthetic = synthetic_data.columns.duplicated().any()
    if duplicate_real or duplicate_synthetic:
        return {
            "status": "INCOMPLETE",
            "metrics": {},
            "errors": [{"component": "privacy", "message": "Duplicate column labels prevent unambiguous record comparison."}],
            "limitations": ["No privacy-risk distance or match count was produced."],
        }

    if not [column for column in real_data.columns if column in synthetic_data.columns]:
        return {
            "status": "INCOMPLETE",
            "metrics": {},
            "errors": [{"component": "privacy", "message": "No common columns are available for record comparison."}],
            "limitations": ["No privacy-risk distance or match count was produced."],
        }
    extra_or_missing = set(real_data.columns) != set(synthetic_data.columns)
    columns = list(real_data.columns)
    base_families = {column: _type_family(real_data[column]) for column in columns}
    incompatible = [
        column for column in columns
        if column in synthetic_data.columns
        and _type_family(real_data[column]) != _type_family(synthetic_data[column])
    ]
    if incompatible or extra_or_missing:
        return {
            "status": "INCOMPLETE",
            "metrics": {},
            "errors": [{
                "component": "privacy",
                "message": "Record comparison requires identical columns and compatible type families.",
                "incompatible_columns": [str(column) for column in incompatible],
                "missing_columns": [str(column) for column in real_data.columns if column not in synthetic_data.columns],
                "unexpected_columns": [str(column) for column in synthetic_data.columns if column not in real_data.columns],
            }],
            "limitations": ["No privacy-risk distance or match count was produced because schemas differ."],
        }
    if not len(real_data) or not len(synthetic_data):
        return {
            "status": "INCOMPLETE",
            "metrics": {},
            "errors": [{"component": "privacy", "message": "Both datasets must contain at least one row."}],
            "limitations": ["No privacy-risk distance or match count was produced."],
        }

    # Align by the reference table's order; column order in synthetic data may differ.
    real_aligned = real_data.loc[:, columns]
    synthetic_aligned = synthetic_data.loc[:, columns]
    families = {
        column: _resolve_feature_family(real_aligned[column], base_families[column])
        for column in columns
    }
    unsupported_columns = [str(c) for c, f in families.items() if f == "unsupported"]
    comparable_columns = [c for c in columns if families[c] != "unsupported"]

    real_keys = _row_keys(real_aligned, columns, families)
    synthetic_keys = _row_keys(synthetic_aligned, columns, families)
    real_counts = Counter(real_keys)
    synthetic_counts = Counter(synthetic_keys)
    matching_keys = set(real_counts) & set(synthetic_counts)
    matched_synthetic_rows = sum(synthetic_counts[key] for key in matching_keys)
    matched_reference_rows = sum(real_counts[key] for key in matching_keys)
    total_matching_pairs = sum(real_counts[key] * synthetic_counts[key] for key in matching_keys)

    # Rare-record exposure: reference records occurring <= rare_record_max_count times.
    rare_keys = {key for key, count in real_counts.items() if count <= rare_record_max_count}
    matched_rare_keys = rare_keys & set(synthetic_counts)
    matched_rare_reference_rows = sum(real_counts[key] for key in matched_rare_keys)
    matched_rare_synthetic_rows = sum(synthetic_counts[key] for key in matched_rare_keys)

    real_sample_positions = _sample_positions(len(real_data), sample_size, random_seed)
    synthetic_sample_positions = _sample_positions(len(synthetic_data), sample_size, random_seed + 1)

    distances, numeric_ranges = _gower_nearest_distances(
        real_aligned,
        synthetic_aligned,
        columns,
        families,
        real_sample_positions,
        synthetic_sample_positions,
        batch_size,
    )
    finite_distances = distances[np.isfinite(distances)]
    if len(finite_distances):
        quantiles = {
            str(q): float(np.quantile(finite_distances, q))
            for q in (0.0, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 1.0)
        }
        nn_mean = float(np.mean(finite_distances))
        nn_std = float(np.std(finite_distances, ddof=1)) if len(finite_distances) > 1 else 0.0
    else:
        quantiles = {}
        nn_mean = None
        nn_std = None

    # Reference-to-reference leave-one-out baseline contextualizes natural data density.
    ref_baseline_quantiles = {}
    if len(real_sample_positions) > 1 and comparable_columns:
        ref_loo, _ = _gower_nearest_distances(
            real_aligned,
            real_aligned,
            columns,
            families,
            real_sample_positions,
            real_sample_positions,
            batch_size,
            exclude_self_positions=True,
        )
        finite_ref = ref_loo[np.isfinite(ref_loo)]
        if len(finite_ref):
            ref_baseline_quantiles = {
                str(q): float(np.quantile(finite_ref, q))
                for q in (0.0, 0.05, 0.25, 0.5, 0.75, 0.95, 1.0)
            }

    attr_disclosure = _attribute_disclosure_indicator(
        real_aligned, synthetic_aligned, quasi_identifiers, sensitive_attributes, families
    )

    warnings = []
    if matched_synthetic_rows > 0:
        warnings.append(
            f"Observed {matched_synthetic_rows} synthetic row(s) matching reference rows verbatim."
        )
    if matched_rare_keys:
        warnings.append(
            f"Observed {len(matched_rare_keys)} exact match(es) against rare reference records (count <= {rare_record_max_count})."
        )
    if unsupported_columns:
        warnings.append(
            f"Excluded unsupported column(s) from Gower distance calculation: {unsupported_columns}."
        )
    if len(real_data) > sample_size or len(synthetic_data) > sample_size:
        warnings.append(
            f"Nearest-neighbor distances used deterministic sampling (limit={sample_size} rows per dataset)."
        )

    return {
        "status": "COMPLETED" if len(finite_distances) or not comparable_columns else "INCOMPLETE",
        "assessment_type": "empirical_indicators",
        "empirical_attacks_performed": (
            ["quasi_identifier_modal_attribute_inference"]
            if attr_disclosure.get("status") == "COMPLETED" else []
        ),
        "formal_privacy_guarantees": None,
        "metrics": {
            "exact_match": {
                "synthetic_rows_with_real_match": int(matched_synthetic_rows),
                "synthetic_row_match_rate": float(matched_synthetic_rows / len(synthetic_data)),
                "reference_rows_matched": int(matched_reference_rows),
                "reference_row_match_rate": float(matched_reference_rows / len(real_data)),
                "unique_matching_record_values": int(len(matching_keys)),
                "total_matching_pairs": int(total_matching_pairs),
                "real_unique_record_values": int(len(real_counts)),
                "synthetic_unique_record_values": int(len(synthetic_counts)),
                "duplicate_rows_real": int(len(real_data) - len(real_counts)),
                "duplicate_rows_synthetic": int(len(synthetic_data) - len(synthetic_counts)),
                "risk_category": "DIRECT_DISCLOSURE_OBSERVED" if matched_synthetic_rows else "NO_EXACT_MATCH_OBSERVED",
                "interpretation": (
                    "Exact equality across all aligned schema columns using BLAKE2b digests purely as equality keys; "
                    "duplicate multiplicities are reported separately. Zero exact matches do NOT prove anonymity."
                ),
                "recommended_mitigation": (
                    "Review generator memorization, training-row duplication, and model regularization when exact matches occur; "
                    "assess the release context even when none are observed."
                ),
            },
            "rare_record_exposure": {
                "rare_record_max_count_threshold": int(rare_record_max_count),
                "total_rare_reference_unique_records": int(len(rare_keys)),
                "rare_reference_records_matched_exactly": int(len(matched_rare_keys)),
                "rare_reference_exact_match_rate": (
                    float(len(matched_rare_keys) / len(rare_keys)) if rare_keys else None
                ),
                "rare_reference_rows_matched": int(matched_rare_reference_rows),
                "synthetic_rows_matching_rare_reference": int(matched_rare_synthetic_rows),
                "interpretation": (
                    "Tracks how many unique/rare reference records (frequency <= threshold) appear verbatim in synthetic output. "
                    "Rare-record reproduction is a heightened memorization indicator."
                ),
            },
            "nearest_neighbor_distance": {
                "name": "complete-record synthetic-to-reference Gower-style distance",
                "range": [0.0, 1.0],
                "direction": "larger indicates less similarity to the closest complete reference record; no universal safe cutoff exists",
                "risk_category": "NOT_CLASSIFIED_NO_UNIVERSAL_THRESHOLD",
                "recommended_mitigation": (
                    "Compare synthetic-to-reference distances against the reference leave-one-out baseline and inspect the closest "
                    "records manually; do not treat any single distance cutoff as a guarantee."
                ),
                "distance_quantiles": quantiles,
                "reference_baseline_quantiles": ref_baseline_quantiles,
                "mean_distance": nn_mean,
                "std_distance": nn_std,
                "histogram": _distance_histogram(finite_distances),
                "sampled_synthetic_rows": int(len(synthetic_sample_positions)),
                "sampled_real_rows": int(len(real_sample_positions)),
                "comparable_feature_count": int(len(comparable_columns)),
                "excluded_unsupported_columns": unsupported_columns,
                "sample_seed": int(random_seed),
                "deterministic_sampling_applied": bool(
                    len(real_data) > sample_size or len(synthetic_data) > sample_size
                ),
                "numeric_real_sample_ranges": {str(column): value for column, value in numeric_ranges.items()},
                "batch_size": int(batch_size),
                "preprocessing": (
                    "For each (synthetic_row, reference_row) pair, feature distances are aggregated across all comparable "
                    "features (mean) BEFORE taking the minimum across complete reference records. Numeric/datetime absolute "
                    "differences are divided by the reference-sample range and capped at 1 (0/1 for zero-range columns); "
                    "categorical/boolean mismatches are 0/1; missing-value agreement is 0 for both missing and 1 for one-sided missing."
                ),
            },
            "attribute_disclosure": attr_disclosure,
        },
        "warnings": warnings,
        "configuration": {
            "sample_size_per_dataset": int(sample_size),
            "random_seed": int(random_seed),
            "batch_size": int(batch_size),
            "rare_record_max_count": int(rare_record_max_count),
            "column_order": [str(column) for column in columns],
            "quasi_identifiers": [str(c) for c in quasi_identifiers] if quasi_identifiers else None,
            "sensitive_attributes": [str(c) for c in sensitive_attributes] if sensitive_attributes else None,
        },
        "limitations": [
            "All metrics are empirical privacy-risk indicators, NOT formal privacy guarantees (no differential privacy or k-anonymity is implemented).",
            "BLAKE2b hashing is used strictly as a canonical row-equality key; hashing does NOT anonymize data or prevent re-identification.",
            "Exact matching checks the full aligned table; missing values match only other missing values in the same column.",
            "Nearest-neighbor distances use equal feature weighting and reference-sample numeric ranges; they are not calibrated to attack success probability.",
            "Membership inference attack evaluation requires an explicit member/non-member split and is not executed in this component.",
        ],
    }
