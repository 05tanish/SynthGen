"""Dataset provenance, fingerprinting, identity validation, and safe splitting."""

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from app.schemas.evaluation import DatasetRole, EvaluationMode, ProvenanceMetadata


class ProvenanceValidationError(ValueError):
    """Raised when dataset identity, integrity, or role checks fail before evaluation."""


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


def safe_resolve_local_source_path(
    source_ref: str,
    allowed_roots: Optional[Iterable[str]] = None,
) -> str:
    """Resolve a local dataset reference safely, preventing path traversal attacks."""
    if not source_ref or "\x00" in source_ref:
        raise ProvenanceValidationError("Dataset source path is empty or contains invalid characters.")
    if ".." in Path(source_ref).parts:
        raise ProvenanceValidationError("Path traversal segments ('..') are not allowed in dataset source paths.")

    resolved = Path(source_ref).resolve()
    if allowed_roots is None:
        from app.core.config import settings
        base = Path(settings.FILE_STORAGE_PATH or "./storage").resolve()
        roots = [base]
    else:
        roots = [Path(r).resolve() for r in allowed_roots]

    if not any(str(resolved) == str(root) or str(resolved).startswith(str(root) + os.sep) for root in roots):
        raise ProvenanceValidationError(
            f"Local dataset path is outside allowed storage roots."
        )
    return str(resolved)


def validate_comparison_identity(
    *,
    reference_dataset_id: Optional[Any],
    synthetic_dataset_id: Optional[Any],
    generation_job_id: Optional[Any] = None,
    expected_job_id: Optional[Any] = None,
    reference_file_path: Optional[str] = None,
    expected_reference_sha256: Optional[str] = None,
    provenance_metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Guard against self-comparison, cross-job contamination, and reference tampering."""
    if reference_dataset_id is not None and synthetic_dataset_id is not None:
        if str(reference_dataset_id) == str(synthetic_dataset_id):
            raise ProvenanceValidationError(
                f"Refusing self-comparison: reference_dataset_id and synthetic_dataset_id are both {reference_dataset_id!r}."
            )

    if generation_job_id is not None and expected_job_id is not None:
        if str(generation_job_id) != str(expected_job_id):
            raise ProvenanceValidationError(
                f"Cross-job contamination detected: expected job {expected_job_id!r}, got {generation_job_id!r}."
            )

    if expected_reference_sha256 and reference_file_path and os.path.exists(reference_file_path):
        actual_sha = compute_file_sha256(reference_file_path)
        if actual_sha and actual_sha.lower() != expected_reference_sha256.lower():
            raise ProvenanceValidationError(
                "Reference dataset integrity check failed: file SHA-256 does not match recorded provenance digest."
            )

    if provenance_metadata is not None:
        if not isinstance(provenance_metadata, dict):
            raise ProvenanceValidationError("Provenance metadata must be a dictionary.")
        role = provenance_metadata.get("dataset_role")
        valid_roles = {r.value for r in DatasetRole}
        if role is not None and role not in valid_roles:
            raise ProvenanceValidationError(f"Invalid dataset_role in provenance metadata: {role!r}.")


def build_provenance_metadata(
    *,
    frame=None,
    dataset_role: str = DatasetRole.REFERENCE.value,
    origin: str = "user_upload",
    provenance_declaration: Optional[str] = None,
    upload_timestamp: Optional[str] = None,
    schema_fingerprint: Optional[str] = None,
    artifact_sha256: Optional[str] = None,
    reference_sha256: Optional[str] = None,
    reference_dataset_id: Optional[Any] = None,
    synthetic_dataset_id: Optional[Any] = None,
    generation_job_id: Optional[Any] = None,
    evaluation_mode: str = EvaluationMode.STANDARD_REFERENCE.value,
    evaluation_run_id: Optional[str] = None,
    holdout_isolated: bool = False,
    train_rows: Optional[int] = None,
    validation_rows: Optional[int] = None,
    holdout_rows: Optional[int] = None,
    generator_name: Optional[str] = None,
    generator_version: Optional[str] = None,
    generation_configuration: Optional[Dict[str, Any]] = None,
    evaluation_configuration: Optional[Dict[str, Any]] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build structured provenance metadata without overclaiming real-world authenticity."""
    declaration = provenance_declaration or DatasetRole.UNKNOWN_PROVENANCE.value
    notes = []
    if origin == "public_benchmark_registry":
        notes.append("Acquired from SynthGen's curated public benchmark registry with recorded license and citation.")
    elif origin == "prompt_seed":
        notes.append(
            "Reference seed was generated by an LLM from a user prompt; it does NOT represent real-world observations."
        )
    else:
        notes.append(
            "User-uploaded reference datasets are user-declared and NOT independently verified as authentic real-world observations."
        )

    if evaluation_mode == EvaluationMode.STRICT_VALIDATION.value and holdout_isolated:
        notes.append(
            "Strict validation split was created before generator fitting; holdout rows were excluded from training and preprocessing."
        )
    elif evaluation_mode == EvaluationMode.STRICT_VALIDATION.value and not holdout_isolated:
        notes.append(
            "Strict validation was requested, but holdout isolation could not be established for this run."
        )
    else:
        notes.append(
            "Standard reference evaluation compares datasets directly; it does not establish leakage-free ML generalization when generator training history is unknown."
        )

    payload: Dict[str, Any] = {
        "dataset_role": dataset_role,
        "origin": origin,
        "provenance_declaration": declaration,
        "upload_timestamp": upload_timestamp,
        "schema_fingerprint": schema_fingerprint or (compute_schema_fingerprint(frame) if frame is not None else None),
        "row_count": int(len(frame)) if frame is not None else None,
        "column_count": int(len(frame.columns)) if frame is not None else None,
        "reference_dataset_id": reference_dataset_id,
        "synthetic_dataset_id": synthetic_dataset_id,
        "generation_job_id": generation_job_id,
        "reference_sha256": reference_sha256,
        "artifact_sha256": artifact_sha256,
        "evaluation_mode": evaluation_mode,
        "evaluation_run_id": evaluation_run_id,
        "holdout_isolated": holdout_isolated,
        "train_rows": int(train_rows) if train_rows is not None else None,
        "validation_rows": int(validation_rows) if validation_rows is not None else None,
        "holdout_rows": int(holdout_rows) if holdout_rows is not None else None,
        "generator_name": generator_name,
        "generator_version": generator_version,
        "generation_configuration": generation_configuration or {},
        "evaluation_configuration": evaluation_configuration or {},
        "notes": notes,
    }
    if extra_fields:
        for k, v in extra_fields.items():
            if v is not None:
                payload[k] = v

    metadata = ProvenanceMetadata(**payload)
    return metadata.model_dump(mode="json")


def split_reference_for_strict_validation(
    reference_df,
    *,
    test_size: float = 0.2,
    validation_size: float = 0.0,
    random_seed: int = 42,
    target_column: Optional[str] = None,
    task_type: Optional[str] = None,
) -> Tuple[Any, ...]:
    """Split reference data BEFORE fitting preprocessing or any synthetic generator.

    When `validation_size == 0.0`, returns `(train_df, holdout_df, split_metadata)`.
    When `validation_size > 0.0`, returns `(train_df, validation_df, holdout_df, split_metadata)`.
    The holdout partition must never be passed to generator.fit(), preprocessing,
    feature selection, or hyperparameter tuning.
    """
    import numpy as np
    from sklearn.model_selection import train_test_split

    if not 0 < test_size < 1:
        raise ValueError("test_size must be strictly between 0 and 1.")
    if not 0 <= validation_size < 1 or (test_size + validation_size) >= 1:
        raise ValueError("validation_size must be >= 0 and test_size + validation_size < 1.")
    if len(reference_df) < (10 if validation_size > 0 else 5):
        raise ValueError("Insufficient reference rows for requested strict validation split.")

    def _safe_stratify(indices, frac):
        if task_type != "classification" or not target_column or target_column not in reference_df.columns:
            return None, ""
        target_series = reference_df.iloc[indices][target_column]
        if not bool(target_series.notna().all()):
            return None, "Target contains missing values; deterministic unstratified split used."
        counts = target_series.astype(str).value_counts()
        proposed_test = max(1, int(np.ceil(len(indices) * frac)))
        if len(counts) > 1 and counts.min() >= 2 and proposed_test >= len(counts):
            return target_series.astype(str), ""
        return None, "Stratification was not feasible; deterministic unstratified split used."

    all_idx = np.arange(len(reference_df))
    strat_all, note1 = _safe_stratify(all_idx, test_size)
    trainval_idx, holdout_idx = train_test_split(
        all_idx,
        test_size=test_size,
        random_state=int(random_seed),
        stratify=strat_all,
    )
    holdout_sorted = np.sort(holdout_idx)
    holdout_df = reference_df.iloc[holdout_sorted].reset_index(drop=True)

    if validation_size > 0:
        rel_val = validation_size / (1.0 - test_size)
        strat_tv, note2 = _safe_stratify(trainval_idx, rel_val)
        train_idx, val_idx = train_test_split(
            trainval_idx,
            test_size=rel_val,
            random_state=int(random_seed) + 1,
            stratify=strat_tv,
        )
        train_sorted = np.sort(train_idx)
        val_sorted = np.sort(val_idx)
        train_df = reference_df.iloc[train_sorted].reset_index(drop=True)
        val_df = reference_df.iloc[val_sorted].reset_index(drop=True)
        metadata = {
            "split_performed_before_training": True,
            "split_scheme": "train_validation_holdout",
            "test_size": float(test_size),
            "validation_size": float(validation_size),
            "random_seed": int(random_seed),
            "stratified": strat_all is not None and strat_tv is not None,
            "split_note": " ".join(p for p in (note1, note2) if p),
            "train_rows": int(len(train_df)),
            "validation_rows": int(len(val_df)),
            "holdout_rows": int(len(holdout_df)),
            "train_indices_sha256": hashlib.sha256(",".join(str(int(i)) for i in train_sorted).encode("utf-8")).hexdigest(),
            "validation_indices_sha256": hashlib.sha256(",".join(str(int(i)) for i in val_sorted).encode("utf-8")).hexdigest(),
            "holdout_indices_sha256": hashlib.sha256(",".join(str(int(i)) for i in holdout_sorted).encode("utf-8")).hexdigest(),
        }
        return train_df, val_df, holdout_df, metadata

    train_sorted = np.sort(trainval_idx)
    train_df = reference_df.iloc[train_sorted].reset_index(drop=True)
    metadata = {
        "split_performed_before_training": True,
        "split_scheme": "train_holdout",
        "test_size": float(test_size),
        "validation_size": 0.0,
        "random_seed": int(random_seed),
        "stratified": strat_all is not None,
        "split_note": note1,
        "train_rows": int(len(train_df)),
        "validation_rows": 0,
        "holdout_rows": int(len(holdout_df)),
        "train_indices_sha256": hashlib.sha256(",".join(str(int(i)) for i in train_sorted).encode("utf-8")).hexdigest(),
        "holdout_indices_sha256": hashlib.sha256(",".join(str(int(i)) for i in holdout_sorted).encode("utf-8")).hexdigest(),
    }
    return train_df, holdout_df, metadata
