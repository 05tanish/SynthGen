"""Robustness and constraint-compliance evaluator for synthetic data."""

from typing import Any, Dict, List, Optional


def evaluate_robustness_constraints(
    reference_data,
    synthetic_data,
    *,
    constraints: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Check domain/range bounds, non-null rules, and optional explicit constraints.

    When explicit `constraints` are not provided, bounds are derived empirically
    from the reference table (`min`/`max` for numeric, observed vocabulary for
    categorical, non-null if reference has zero nulls) and clearly flagged as
    reference-derived rather than formal business rules.

    Supported explicit constraint keys per column:
      - min: numeric lower bound
      - max: numeric upper bound
      - allowed_values: list of permitted categorical values
      - nullable: bool (False requires zero nulls)
      - unique: bool (True requires no duplicate values among non-null entries)
    """
    import numpy as np
    import pandas as pd
    from app.tools.schema_evaluator import _type_family

    if reference_data.empty or synthetic_data.empty:
        return {
            "status": "INCOMPLETE",
            "metrics": {},
            "warnings": ["Empty dataset prevents robustness and constraint checks."],
            "errors": [{"component": "robustness_constraints", "message": "Both datasets must contain at least one row."}],
            "limitations": ["No constraint checks were executed on empty inputs."],
        }

    explicit_constraints = constraints or {}
    checks: List[Dict[str, Any]] = []
    total_checks_evaluated = 0
    total_violations = 0
    warnings: List[str] = []

    shared_unique = [
        c for c in reference_data.columns
        if c in synthetic_data.columns
        and list(reference_data.columns).count(c) == 1
        and list(synthetic_data.columns).count(c) == 1
    ]

    for col in shared_unique:
        col_name = str(col)
        ref_s = reference_data[col]
        synth_s = synthetic_data[col]
        family = _type_family(ref_s)
        rule = explicit_constraints.get(col_name, {})
        source = "explicit_constraint" if rule else "reference_derived"

        # 1. Non-null check
        must_be_non_null = (rule.get("nullable") is False) or (not rule and int(ref_s.isna().sum()) == 0)
        if must_be_non_null:
            null_violations = int(synth_s.isna().sum())
            total_checks_evaluated += len(synth_s)
            total_violations += null_violations
            checks.append({
                "column": col_name,
                "constraint": "not_null",
                "source": "explicit_constraint" if rule.get("nullable") is False else "reference_derived",
                "violations": null_violations,
                "checked_values": int(len(synth_s)),
                "violation_rate": float(null_violations / len(synth_s)),
                "passed": null_violations == 0,
            })

        # 2. Numeric range check
        if family == "numeric":
            ref_num = pd.to_numeric(ref_s, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
            synth_num = pd.to_numeric(synth_s, errors="coerce").to_numpy(dtype=float, na_value=np.nan)
            ref_valid = ref_num[np.isfinite(ref_num)]
            synth_valid = synth_num[np.isfinite(synth_num)]
            lower = rule.get("min") if "min" in rule else (float(np.min(ref_valid)) if len(ref_valid) else None)
            upper = rule.get("max") if "max" in rule else (float(np.max(ref_valid)) if len(ref_valid) else None)
            if (lower is not None or upper is not None) and len(synth_valid):
                below = int(np.sum(synth_valid < float(lower))) if lower is not None else 0
                above = int(np.sum(synth_valid > float(upper))) if upper is not None else 0
                viol = below + above
                total_checks_evaluated += int(len(synth_valid))
                total_violations += viol
                checks.append({
                    "column": col_name,
                    "constraint": "numeric_range",
                    "source": source if ("min" in rule or "max" in rule) else "reference_derived",
                    "min": float(lower) if lower is not None else None,
                    "max": float(upper) if upper is not None else None,
                    "below_min_count": below,
                    "above_max_count": above,
                    "violations": viol,
                    "checked_values": int(len(synth_valid)),
                    "violation_rate": float(viol / len(synth_valid)),
                    "passed": viol == 0,
                })

        # 3. Categorical allowed-values domain check
        elif family in {"categorical", "boolean"}:
            allowed = rule.get("allowed_values")
            ref_non_null = ref_s.dropna().astype(str)
            is_reference_unique_id = (
                allowed is None
                and family == "categorical"
                and len(ref_non_null) >= 5
                and ref_non_null.nunique() == len(ref_non_null)
            )
            if is_reference_unique_id:
                warnings.append(
                    f"Column '{col_name}' is 100% unique in reference data (likely an identifier/primary key); "
                    "skipped reference-derived allowed_domain check so freshly generated synthetic IDs are not flagged as violations."
                )
            else:
                if allowed is not None:
                    allowed_set = {str(v) for v in allowed}
                    check_source = "explicit_constraint"
                else:
                    allowed_set = set(ref_non_null.unique())
                    check_source = "reference_derived"
                synth_valid = synth_s.dropna().astype(str)
                if len(synth_valid):
                    invalid_mask = ~synth_valid.isin(allowed_set)
                    viol = int(invalid_mask.sum())
                    total_checks_evaluated += int(len(synth_valid))
                    total_violations += viol
                    checks.append({
                        "column": col_name,
                        "constraint": "allowed_domain",
                        "source": check_source,
                        "violations": viol,
                        "checked_values": int(len(synth_valid)),
                        "violation_rate": float(viol / len(synth_valid)),
                        "example_violations": sorted(set(synth_valid[invalid_mask]))[:10],
                        "passed": viol == 0,
                    })

        # 4. Explicit uniqueness constraint
        if rule.get("unique") is True:
            non_null = synth_s.dropna()
            dup_viol = int(non_null.duplicated().sum())
            total_checks_evaluated += int(len(non_null))
            total_violations += dup_viol
            checks.append({
                "column": col_name,
                "constraint": "unique",
                "source": "explicit_constraint",
                "violations": dup_viol,
                "checked_values": int(len(non_null)),
                "violation_rate": float(dup_viol / len(non_null)) if len(non_null) else 0.0,
                "passed": dup_viol == 0,
            })

    overall_rate = float(total_violations / total_checks_evaluated) if total_checks_evaluated else None
    failed_checks = [c for c in checks if not c["passed"]]
    if failed_checks:
        warnings.append(
            f"{len(failed_checks)} of {len(checks)} robustness/constraint check(s) reported violations."
        )
    if not explicit_constraints:
        warnings.append(
            "No explicit domain constraints were configured; bounds were derived empirically from the reference table."
        )

    return {
        "status": "COMPLETED" if checks else "INCOMPLETE",
        "metrics": {
            "total_constraints_checked": len(checks),
            "passed_constraints": len(checks) - len(failed_checks),
            "failed_constraints": len(failed_checks),
            "total_violations": int(total_violations),
            "total_values_checked": int(total_checks_evaluated),
            "overall_violation_rate": overall_rate,
            "checks": checks,
        },
        "warnings": warnings,
        "errors": [],
        "configuration": {
            "explicit_constraint_columns": sorted(explicit_constraints.keys()),
            "fallback_mode": "reference_derived_bounds",
        },
        "limitations": [
            "Reference-derived bounds only measure whether synthetic values stay within observed sample ranges; out-of-range values may still be valid in the true domain.",
            "Cross-column business rules (e.g., end_date >= start_date) are not automatically inferred and require explicit rule extensions.",
        ],
    }
