"""Task-aware dataset qualification engine (READY / CONDITIONALLY_READY / UNSUITABLE).

Qualification depends strictly on the intended task and experiment mode. No
arbitrary universal quality score is applied. For example, missing values are
acceptable (CONDITIONALLY_READY) for robustness testing, and class imbalance is
NOT automatically treated as unsuitable.
"""

from typing import Any, Dict, List, Optional


READY = "READY"
CONDITIONALLY_READY = "CONDITIONALLY_READY"
UNSUITABLE = "UNSUITABLE"


def qualify_dataset(
    profile: Dict[str, Any],
    *,
    intended_task: str = "synthetic_generation",  # synthetic_generation | ml_benchmark | robustness_test | privacy_evaluation
    target_column: Optional[str] = None,
    task_type: Optional[str] = None,
    require_complete_records: bool = False,
    provenance: Optional[Dict[str, Any]] = None,
    generator_compatibility: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assess 12 independent dimensions and emit READY / CONDITIONALLY_READY / UNSUITABLE."""
    summary = profile.get("summary") or {}
    row_count = int(summary.get("row_count", 0))
    col_count = int(summary.get("column_count", 0))
    dup_cols = summary.get("duplicate_column_names") or []
    missing_rate = float(summary.get("overall_missing_rate", 0.0))
    dup_rate = float(summary.get("duplicate_rate", 0.0))
    invalid_num = int(summary.get("invalid_numeric_column_count", 0))
    inconsistent_cats = int(summary.get("inconsistent_category_column_count", 0))
    leakage = profile.get("leakage_warnings") or []
    identifiers = profile.get("potential_identifiers") or []
    high_card = profile.get("high_cardinality_columns") or []
    constant_cols = profile.get("constant_columns") or []
    prov = provenance or {}

    dimensions: Dict[str, Dict[str, Any]] = {}
    reasons: List[str] = []
    warnings: List[str] = []
    required_preparation: List[str] = []
    unsupported_operations: List[str] = []
    hard_block = False
    conditional = False

    # 1. Structural validity
    if row_count == 0 or col_count == 0:
        dimensions["structural_validity"] = {"status": UNSUITABLE, "evidence": {"rows": row_count, "columns": col_count}}
        reasons.append("Dataset is empty (0 rows or 0 columns).")
        hard_block = True
    elif dup_cols:
        dimensions["structural_validity"] = {"status": CONDITIONALLY_READY, "evidence": {"duplicate_column_names": dup_cols}}
        reasons.append(f"Duplicate column names detected: {dup_cols}.")
        required_preparation.append("rename_duplicate_columns")
        unsupported_operations.append("name_based_evaluation")
        conditional = True
    else:
        dimensions["structural_validity"] = {"status": READY, "evidence": {"rows": row_count, "columns": col_count}}

    # 2. Completeness
    if missing_rate == 0.0:
        dimensions["completeness"] = {"status": READY, "evidence": {"overall_missing_rate": 0.0}}
    elif require_complete_records:
        dimensions["completeness"] = {"status": UNSUITABLE, "evidence": {"overall_missing_rate": missing_rate}}
        reasons.append("Experiment requires complete records, but dataset contains missing values.")
        hard_block = True
    elif intended_task == "robustness_test":
        dimensions["completeness"] = {"status": READY, "evidence": {"overall_missing_rate": missing_rate, "note": "Preserved intentionally for robustness testing."}}
    else:
        dimensions["completeness"] = {"status": CONDITIONALLY_READY, "evidence": {"overall_missing_rate": missing_rate}}
        warnings.append(f"Dataset contains {missing_rate:.1%} missing cells; verify generator missing-value handling.")
        required_preparation.append("review_missing_value_strategy")
        conditional = True

    # 3. Consistency
    if inconsistent_cats == 0 and not (profile.get("type_inconsistencies") or []):
        dimensions["consistency"] = {"status": READY, "evidence": {"inconsistent_categories": 0, "type_inconsistencies": 0}}
    else:
        dimensions["consistency"] = {
            "status": CONDITIONALLY_READY,
            "evidence": {
                "inconsistent_categories": inconsistent_cats,
                "type_inconsistencies": len(profile.get("type_inconsistencies") or []),
            },
        }
        warnings.append("Found whitespace/case category variants or numeric/date values stored as text.")
        required_preparation.append("review_type_and_category_normalization")
        conditional = True

    # 4. Data quality
    if invalid_num > 0:
        dimensions["data_quality"] = {"status": CONDITIONALLY_READY, "evidence": {"invalid_numeric_columns": invalid_num, "duplicate_rate": dup_rate}}
        warnings.append(f"{invalid_num} column(s) contain non-finite or unparseable numeric values.")
        required_preparation.append("handle_invalid_numeric_values")
        conditional = True
    elif dup_rate > 0.25:
        dimensions["data_quality"] = {"status": CONDITIONALLY_READY, "evidence": {"duplicate_rate": dup_rate}}
        warnings.append(f"High duplicate row rate ({dup_rate:.1%}); consider reviewing whether duplicates are legitimate.")
        conditional = True
    else:
        dimensions["data_quality"] = {"status": READY, "evidence": {"duplicate_rate": dup_rate, "invalid_numeric_columns": 0}}

    # 5. Dataset size
    if row_count < 8:
        dimensions["dataset_size"] = {"status": UNSUITABLE, "evidence": {"rows": row_count, "minimum_operational_rows": 8}}
        reasons.append(f"Only {row_count} rows available; minimum 8 rows required for tabular synthetic generation.")
        hard_block = True
    elif row_count < 50:
        dimensions["dataset_size"] = {"status": CONDITIONALLY_READY, "evidence": {"rows": row_count}}
        warnings.append(f"Small dataset ({row_count} rows): statistical distances and ML utility estimates will have high variance.")
        if intended_task == "ml_benchmark":
            conditional = True
    else:
        dimensions["dataset_size"] = {"status": READY, "evidence": {"rows": row_count}}

    # 6. Diversity
    if len(constant_cols) == col_count and col_count > 0:
        dimensions["diversity"] = {"status": UNSUITABLE, "evidence": {"constant_columns": constant_cols}}
        reasons.append("All columns are constant; no variation exists to learn or evaluate.")
        hard_block = True
    elif high_card or constant_cols:
        dimensions["diversity"] = {"status": CONDITIONALLY_READY, "evidence": {"high_cardinality_columns": high_card, "constant_columns": constant_cols}}
        if high_card:
            warnings.append(f"High-cardinality column(s) detected: {high_card}. Deep generative models may memorize or struggle.")
        conditional = True
    else:
        dimensions["diversity"] = {"status": READY, "evidence": {"high_cardinality_columns": [], "constant_columns": []}}

    # 7. Statistical characteristics
    imbalance = profile.get("class_imbalance")
    stat_notes = []
    if imbalance and imbalance.get("is_imbalanced"):
        stat_notes.append(imbalance["interpretation"])
        warnings.append(imbalance["interpretation"])
    if leakage:
        stat_notes.append(f"{len(leakage)} potential target leakage signal(s) detected.")
        warnings.append(f"Potential target leakage flagged for: {[l['feature'] for l in leakage]}.")
        conditional = True
    dimensions["statistical_characteristics"] = {
        "status": CONDITIONALLY_READY if leakage else READY,
        "evidence": {"class_imbalance": imbalance, "leakage_warnings": len(leakage)},
        "notes": stat_notes,
    }

    # 8. Relevance to intended use
    if identifiers:
        warnings.append(f"Potential identifier column(s) detected: {[i['column'] for i in identifiers]}. Review before privacy-sensitive sharing.")
    dimensions["relevance_to_intended_use"] = {
        "status": READY,
        "evidence": {"intended_task": intended_task, "potential_identifiers": identifiers},
    }

    # 9. Generator compatibility
    if generator_compatibility is not None:
        any_ok = any(g.get("compatible") for g in generator_compatibility)
        dimensions["generator_compatibility"] = {
            "status": READY if any_ok else UNSUITABLE,
            "evidence": {"compatible_generators": [g["generator"] for g in generator_compatibility if g.get("compatible")]},
        }
        if not any_ok:
            reasons.append("No configured generator is compatible with this dataset.")
            hard_block = True
    else:
        dimensions["generator_compatibility"] = {"status": READY, "evidence": {"note": "Assessed separately."}}

    # 10. Evaluation compatibility
    if intended_task == "ml_benchmark" and (not target_column or target_column not in (profile.get("columns") or {}) or task_type not in {"classification", "regression"}):
        dimensions["evaluation_compatibility"] = {
            "status": CONDITIONALLY_READY,
            "evidence": {"target_column": target_column, "task_type": task_type},
        }
        reasons.append("ML utility benchmarking requires an explicit valid target_column and task_type.")
        unsupported_operations.append("ml_utility_trtr_tstr")
        conditional = True
    else:
        dimensions["evaluation_compatibility"] = {
            "status": READY,
            "evidence": {"target_column": target_column, "task_type": task_type},
        }

    # 11. Provenance
    origin = prov.get("origin") or "unknown"
    auth = prov.get("authenticity_status") or "unknown"
    if origin == "prompt_seed":
        dimensions["provenance"] = {"status": CONDITIONALLY_READY, "evidence": {"origin": origin, "authenticity_status": auth}}
        warnings.append("Dataset is an LLM-generated seed, not authentic real-world observations.")
    elif origin == "public_benchmark_registry":
        dimensions["provenance"] = {"status": READY, "evidence": {"origin": origin, "authenticity_status": auth}}
    else:
        dimensions["provenance"] = {"status": CONDITIONALLY_READY, "evidence": {"origin": origin, "authenticity_status": auth}}
        warnings.append("User-uploaded provenance is self-declared and not independently verified.")

    # 12. Licensing
    license_name = prov.get("license")
    if origin == "public_benchmark_registry" and not license_name:
        dimensions["licensing"] = {"status": UNSUITABLE, "evidence": {"license": None}}
        reasons.append("Public benchmark dataset is missing license metadata.")
        hard_block = True
    else:
        dimensions["licensing"] = {
            "status": READY if license_name or prov.get("evaluation_permission_granted") else CONDITIONALLY_READY,
            "evidence": {"license": license_name, "evaluation_permission_granted": prov.get("evaluation_permission_granted")},
        }

    if hard_block:
        overall = UNSUITABLE
    elif conditional:
        overall = CONDITIONALLY_READY
    else:
        overall = READY

    return {
        "qualification_status": overall,
        "intended_task": intended_task,
        "dimensions": dimensions,
        "reasons": reasons,
        "warnings": warnings,
        "required_preparation": sorted(set(required_preparation)),
        "unsupported_operations": sorted(set(unsupported_operations)),
        "known_limitations": [
            "Qualification evaluates empirical readiness for the requested task; it does not certify domain authenticity or legal compliance.",
            "Class imbalance alone is NOT treated as unsuitable; choose stratified splits and suitable metrics instead.",
        ],
    }
