"""Explicit generator compatibility assessment for SynthGen synthesizers."""

import os
from typing import Any, Dict, List


def assess_generator_compatibility(
    profile: Dict[str, Any],
    *,
    allow_slow_models: bool = None,
) -> List[Dict[str, Any]]:
    """Evaluate GaussianCopula, CTGAN, and TVAE compatibility against a dataset profile.

    Never assumes one generator is best for every dataset. Surfaces runtime
    restrictions (e.g. ALLOW_SLOW_MODELS) and data limitations explicitly.
    """
    if allow_slow_models is None:
        allow_slow_models = os.getenv("ALLOW_SLOW_MODELS", "false").lower() == "true"

    summary = profile.get("summary") or {}
    row_count = int(summary.get("row_count", 0))
    col_count = int(summary.get("column_count", 0))
    missing_rate = float(summary.get("overall_missing_rate", 0.0))
    high_card = profile.get("high_cardinality_columns") or []
    dup_cols = summary.get("duplicate_column_names") or []
    invalid_num = int(summary.get("invalid_numeric_column_count", 0))

    specs = [
        {
            "generator": "GaussianCopula",
            "library": "sdv.single_table.GaussianCopulaSynthesizer",
            "supports_numeric": True,
            "supports_categorical": True,
            "supports_mixed": True,
            "supports_missing": True,
            "requires_gpu": False,
            "min_recommended_rows": 20,
            "enabled_in_runtime": True,
        },
        {
            "generator": "CTGAN",
            "library": "sdv.single_table.CTGANSynthesizer",
            "supports_numeric": True,
            "supports_categorical": True,
            "supports_mixed": True,
            "supports_missing": True,
            "requires_gpu": False,
            "min_recommended_rows": 200,
            "enabled_in_runtime": bool(allow_slow_models),
        },
        {
            "generator": "TVAE",
            "library": "sdv.single_table.TVAESynthesizer",
            "supports_numeric": True,
            "supports_categorical": True,
            "supports_mixed": True,
            "supports_missing": True,
            "requires_gpu": False,
            "min_recommended_rows": 200,
            "enabled_in_runtime": bool(allow_slow_models),
        },
    ]

    results = []
    for spec in specs:
        reasons = []
        warnings = []
        compatible = True

        if row_count < 8 or col_count == 0:
            compatible = False
            reasons.append("Dataset has fewer than 8 rows or 0 columns.")
        if dup_cols:
            compatible = False
            reasons.append(f"Duplicate column names must be resolved before fitting: {dup_cols}.")
        if invalid_num > 0:
            warnings.append("Dataset contains non-finite/invalid numeric values; verify preparation first.")
        if missing_rate > 0:
            warnings.append(f"Missing values ({missing_rate:.1%}) will be modeled via SDV null handling; inspect missingness fidelity post-generation.")
        if high_card:
            warnings.append(f"High-cardinality columns ({high_card}) increase training cost and risk category memorization/collapse.")
        if row_count < spec["min_recommended_rows"]:
            warnings.append(f"Small sample ({row_count} rows < {spec['min_recommended_rows']} recommended for {spec['generator']}).")
        if spec["generator"] == "GaussianCopula" and high_card:
            warnings.append("GaussianCopula assumes parametric marginals/copula and may underfit multi-modal or complex discrete patterns.")
        if not spec["enabled_in_runtime"]:
            compatible = False
            reasons.append("Disabled by runtime configuration (ALLOW_SLOW_MODELS=false).")

        status = (
            "INCOMPATIBLE" if not compatible
            else "COMPATIBLE_WITH_WARNINGS" if warnings
            else "COMPATIBLE"
        )
        results.append({
            "generator": spec["generator"],
            "library": spec["library"],
            "compatible": compatible,
            "enabled_in_runtime": spec["enabled_in_runtime"],
            "status": status,
            "reasons": reasons,
            "warnings": warnings,
            "capabilities": {
                "numeric": spec["supports_numeric"],
                "categorical": spec["supports_categorical"],
                "mixed_types": spec["supports_mixed"],
                "missing_values": spec["supports_missing"],
            },
        })
    return results
