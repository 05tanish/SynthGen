"""Dataset provenance, fingerprinting, and leakage-free splitting helpers."""

import hashlib
import json
import os
from typing import Any, Dict, Optional, Tuple

from app.schemas.evaluation import DatasetRole, EvaluationMode, ProvenanceMetadata


def compute_bytes_sha256(payload: bytes) -> str:
    """Return the hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(payload).hexdigest()


def compute_file_sha256(file_path: Optional[str]) -> Optional[str]:
    """Return the hex SHA-256 digest of a file, or None if unavailable."""
    if not file_path or not os.path.exists(file_path):
        return None
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_schema_fingerprint(frame) -> str:
    """Deterministic SHA-256 fingerprint of ordered column names and type families."""
    from app.tools.schema_evaluator import _type_family

    entries = [
        {"name": str(column), "type_family": _type_family(frame.iloc[:, idx])}
        for idx, column in enumerate(frame.columns)
    ]
    payload = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_provenance_metadata(
    *,
    frame=None,
    dataset_role: str = DatasetRole.REFERENCE.value,
    origin: str = "user_upload",
    provenance_declaration: Optional[str] = None,
    upload_timestamp: Optional[str] = None,
    artifact_sha256: Optional[str] = None,
    evaluation_mode: str = EvaluationMode.STANDARD_REFERENCE.value,
    evaluation_run_id: Optional[str] = None,
    holdout_isolated: bool = False,
    train_rows: Optional[int] = None,
    holdout_rows: Optional[int] = None,
    generator_name: Optional[str] = None,
    generator_version: Optional[str] = None,
    generation_configuration: Optional[Dict[str, Any]] = None,
    evaluation_configuration: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build structured provenance metadata without overclaiming real-world authenticity."""
    declaration = provenance_declaration or DatasetRole.UNKNOWN_PROVENANCE.value
    notes = [
        "User-uploaded reference datasets are not automatically verified to be authentic real-world observations.",
    ]
    if evaluation_mode == EvaluationMode.STRICT_VALIDATION.value and holdout_isolated:
        notes.append(
            "Strict validation split was created before generator fitting; the holdout partition was excluded from training."
        )
    elif evaluation_mode == EvaluationMode.STRICT_VALIDATION.value and not holdout_isolated:
        notes.append(
            "Strict validation was requested, but holdout isolation could not be established for this run."
        )
    else:
        notes.append(
            "Standard reference evaluation compares datasets directly; it does not establish leakage-free ML generalization when generator training history is unknown."
        )

    metadata = ProvenanceMetadata(
        dataset_role=dataset_role,
        origin=origin,
        provenance_declaration=declaration,
        upload_timestamp=upload_timestamp,
        schema_fingerprint=compute_schema_fingerprint(frame) if frame is not None else None,
        row_count=int(len(frame)) if frame is not None else None,
        column_count=int(len(frame.columns)) if frame is not None else None,
        artifact_sha256=artifact_sha256,
        evaluation_mode=evaluation_mode,
        evaluation_run_id=evaluation_run_id,
        holdout_isolated=holdout_isolated,
        train_rows=int(train_rows) if train_rows is not None else None,
        holdout_rows=int(holdout_rows) if holdout_rows is not None else None,
        generator_name=generator_name,
        generator_version=generator_version,
        generation_configuration=generation_configuration or {},
        evaluation_configuration=evaluation_configuration or {},
        notes=notes,
    )
    return metadata.model_dump(mode="json")


def split_reference_for_strict_validation(
    reference_df,
    *,
    test_size: float = 0.2,
    random_seed: int = 42,
    target_column: Optional[str] = None,
    task_type: Optional[str] = None,
) -> Tuple[Any, Any, Dict[str, Any]]:
    """Split reference data BEFORE fitting preprocessing or any synthetic generator.

    Returns (train_df, holdout_df, split_metadata). The holdout partition must
    never be passed to generator.fit() or any training-time preprocessor.
    """
    import numpy as np
    from sklearn.model_selection import train_test_split

    if not 0 < test_size < 1:
        raise ValueError("test_size must be strictly between 0 and 1.")
    if len(reference_df) < 5:
        raise ValueError("Strict validation requires at least 5 reference rows.")

    stratify = None
    split_note = ""
    if task_type == "classification" and target_column and target_column in reference_df.columns:
        target_series = reference_df[target_column]
        valid_mask = target_series.notna()
        if bool(valid_mask.all()):
            counts = target_series.astype(str).value_counts()
            proposed_test = max(1, int(np.ceil(len(reference_df) * test_size)))
            if len(counts) > 1 and counts.min() >= 2 and proposed_test >= len(counts):
                stratify = target_series.astype(str)
            else:
                split_note = "Stratification was not feasible; deterministic unstratified split used."
        else:
            split_note = "Target contains missing values; deterministic unstratified split used before generator training."

    train_idx, holdout_idx = train_test_split(
        np.arange(len(reference_df)),
        test_size=test_size,
        random_state=int(random_seed),
        stratify=stratify,
    )
    train_df = reference_df.iloc[np.sort(train_idx)].reset_index(drop=True)
    holdout_df = reference_df.iloc[np.sort(holdout_idx)].reset_index(drop=True)

    metadata = {
        "split_performed_before_training": True,
        "test_size": float(test_size),
        "random_seed": int(random_seed),
        "stratified": stratify is not None,
        "split_note": split_note,
        "train_rows": int(len(train_df)),
        "holdout_rows": int(len(holdout_df)),
        "train_indices_sha256": hashlib.sha256(
            ",".join(str(int(i)) for i in np.sort(train_idx)).encode("utf-8")
        ).hexdigest(),
        "holdout_indices_sha256": hashlib.sha256(
            ",".join(str(int(i)) for i in np.sort(holdout_idx)).encode("utf-8")
        ).hexdigest(),
    }
    return train_df, holdout_df, metadata
