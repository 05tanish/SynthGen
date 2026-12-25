"""Evidently-based distribution drift comparison for real and synthetic data."""

import json
from typing import Any, Dict


def evaluate_with_evidently(real_data, synthetic_data) -> Dict[str, Any]:
    """Compare synthetic data (current) with real data (reference).

    Evidently reports distribution drift. Drift is descriptive and does not make
    a synthetic-data quality acceptance decision.
    """
    common_columns = [column for column in real_data.columns if column in synthetic_data.columns]
    if not common_columns:
        return {
            "status": "INCOMPLETE",
            "errors": [],
            "limitations": ["Evidently requires at least one shared column to compare."],
            "shared_column_count": 0,
        }
    if real_data.empty or synthetic_data.empty:
        return {
            "status": "INCOMPLETE",
            "errors": [],
            "limitations": ["Evidently requires non-empty reference and current datasets."],
            "shared_column_count": len(common_columns),
        }

    from evidently import Report
    from evidently.presets import DataDriftPreset

    report = Report([DataDriftPreset(columns=common_columns)])
    snapshot = report.run(
        current_data=synthetic_data[common_columns],
        reference_data=real_data[common_columns],
    )
    # The simplified JSON contains metric and test results, without rendered HTML widgets.
    results = json.loads(snapshot.json())
    return {
        "status": "COMPLETED",
        "provider": "Evidently AI",
        "metric": "DataDriftPreset",
        "reference_dataset": "real",
        "current_dataset": "synthetic",
        "shared_columns": [str(column) for column in common_columns],
        "shared_column_count": len(common_columns),
        "results": results,
        "limitations": [
            "Drift indicates distribution differences and is not, by itself, a synthetic-data quality score or acceptance decision."
        ],
    }
