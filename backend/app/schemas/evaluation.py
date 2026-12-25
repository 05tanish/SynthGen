from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class EvaluationStatus(str, Enum):
    UNKNOWN = "UNKNOWN"
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    INCOMPLETE = "INCOMPLETE"
    SKIPPED = "SKIPPED"
    NOT_EVALUATED = "NOT_EVALUATED"


class EvaluationMode(str, Enum):
    STANDARD_REFERENCE = "standard_reference"
    STRICT_VALIDATION = "strict_validation"
    PROMPT_SEED = "prompt_seed"


class DatasetRole(str, Enum):
    REFERENCE = "reference"
    TRAINING = "training"
    VALIDATION = "validation"
    SYNTHETIC = "synthetic"
    BENCHMARK = "benchmark"
    UNKNOWN_PROVENANCE = "unknown_provenance"


class AcceptanceStatus(str, Enum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    UNDETERMINED = "UNDETERMINED"


class ReleaseStatus(str, Enum):
    APPROVED_FOR_RELEASE = "APPROVED_FOR_RELEASE"
    BLOCKED_REJECTED = "BLOCKED_REJECTED"
    BLOCKED_UNDETERMINED = "BLOCKED_UNDETERMINED"
    UNAPPROVED_NO_POLICY = "UNAPPROVED_NO_POLICY"
    NOT_EVALUATED = "NOT_EVALUATED"
    NOT_READY = "NOT_READY"


class EvidenceCategory(str, Enum):
    A_UPLOADED_STRICT = "A_UPLOADED_STRICT"          # User-uploaded reference + strict isolated holdout
    B_PROMPT_SEED_STRICT = "B_PROMPT_SEED_STRICT"    # LLM-generated prompt seed + strict isolated holdout
    C_STANDARD_REFERENCE = "C_STANDARD_REFERENCE"    # No independently isolated pre-training holdout
    D_INDEPENDENT_BENCHMARK = "D_INDEPENDENT_BENCHMARK"  # Independent public benchmark + strict holdout


class ComponentResult(BaseModel):
    """Consistent structured result emitted by every evaluation component."""

    model_config = ConfigDict(extra="allow")

    component_name: str
    status: EvaluationStatus
    metrics: Dict[str, Any] = Field(default_factory=dict)
    interpretation: str = ""
    warnings: List[str] = Field(default_factory=list)
    errors: List[Dict[str, Any]] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    execution_time_seconds: Optional[float] = None
    configuration: Dict[str, Any] = Field(default_factory=dict)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class PolicyCheckResult(BaseModel):
    """Outcome of a single explicit acceptance criterion."""

    criterion: str
    component: str
    status: str  # PASS | FAIL | UNDETERMINED | SKIPPED
    actual_value: Any = None
    threshold: Any = None
    direction: str = ""
    reason: str = ""


class AcceptancePolicy(BaseModel):
    """Configurable, use-case-aware acceptance policy.

    No opaque weighted composite score is used. Every check is evaluated
    explicitly against caller-supplied or profile-defined criteria.
    """

    model_config = ConfigDict(extra="allow")

    profile: str = "none"  # none | automatic (system-owned) | general | schema_conformance | privacy_sensitive | ml_development | custom
    require_schema_valid: bool = True
    require_no_missing_columns: bool = True
    require_no_incompatible_types: bool = True
    max_exact_match_rate: Optional[float] = None
    min_nn_distance_p05: Optional[float] = None
    max_trtr_tstr_f1_drop: Optional[float] = None
    max_trtr_tstr_r2_drop: Optional[float] = None
    max_constraint_violation_rate: Optional[float] = None
    max_tvd_per_column: Optional[float] = None
    require_ml_utility: bool = False
    require_strict_validation_for_ml: bool = False
    require_strict_validation: bool = False
    require_independent_benchmark: bool = False
    allowed_evidence_categories: Optional[List[str]] = None


class AcceptanceDecision(BaseModel):
    """Explicit policy outcome distinct from evaluation execution status."""

    status: AcceptanceStatus = AcceptanceStatus.UNDETERMINED
    accepted: Optional[bool] = None
    policy_profile: str = "none"
    policy_configured: bool = False
    evidence_category: str = EvidenceCategory.C_STANDARD_REFERENCE.value
    checks: List[PolicyCheckResult] = Field(default_factory=list)
    reasons: List[str] = Field(default_factory=list)
    summary: str = ""


class ProvenanceMetadata(BaseModel):
    """Tracks origin and role without overclaiming authentic real-world provenance."""

    model_config = ConfigDict(extra="allow")

    dataset_role: str = DatasetRole.REFERENCE.value
    origin: str = "user_upload"
    provenance_declaration: str = DatasetRole.UNKNOWN_PROVENANCE.value
    upload_timestamp: Optional[str] = None
    schema_fingerprint: Optional[str] = None
    row_count: Optional[int] = None
    column_count: Optional[int] = None
    reference_dataset_id: Optional[Any] = None
    synthetic_dataset_id: Optional[Any] = None
    generation_job_id: Optional[Any] = None
    reference_sha256: Optional[str] = None
    artifact_sha256: Optional[str] = None
    dataset_name: Optional[str] = None
    dataset_description: Optional[str] = None
    dataset_purpose: Optional[str] = None
    evaluation_permission_granted: Optional[bool] = None
    authenticity_status: Optional[str] = None
    benchmark_id: Optional[str] = None
    benchmark_source: Optional[str] = None
    benchmark_url: Optional[str] = None
    license: Optional[str] = None
    citation: Optional[str] = None
    benchmark_version: Optional[str] = None
    download_timestamp: Optional[str] = None
    evaluation_mode: str = EvaluationMode.STANDARD_REFERENCE.value
    evaluation_protocol: Optional[str] = None  # strict_pre_split | standard_reference
    evidence_category: Optional[str] = None
    reference_source: Optional[str] = None
    generator_training_source: Optional[str] = None
    requested_seed_rows: Optional[int] = None
    actual_seed_rows: Optional[int] = None
    requested_synthetic_rows: Optional[int] = None
    evaluation_run_id: Optional[str] = None
    holdout_isolated: bool = False
    train_rows: Optional[int] = None
    validation_rows: Optional[int] = None
    holdout_rows: Optional[int] = None
    generator_name: Optional[str] = None
    generator_version: Optional[str] = None
    generation_configuration: Dict[str, Any] = Field(default_factory=dict)
    evaluation_configuration: Dict[str, Any] = Field(default_factory=dict)
    notes: List[str] = Field(default_factory=list)


class IterationRecord(BaseModel):
    """Snapshot of a single generate-and-evaluate iteration."""

    model_config = ConfigDict(extra="allow")

    iteration: int
    plan: Dict[str, Any] = Field(default_factory=dict)
    generator_metadata: Dict[str, Any] = Field(default_factory=dict)
    artifact_sha256: Optional[str] = None
    evaluation_status: str = EvaluationStatus.UNKNOWN.value
    acceptance_status: str = AcceptanceStatus.UNDETERMINED.value
    quality_accepted: Optional[bool] = None
    component_statuses: Dict[str, str] = Field(default_factory=dict)
    objective_summary: Dict[str, Any] = Field(default_factory=dict)
    is_best: bool = False


class EvaluationReport(BaseModel):
    """Current evaluation result, while accepting older persisted report shapes."""

    model_config = ConfigDict(extra="allow")

    schema_version: str = "2.0.0"
    evaluation_run_id: Optional[str] = None
    evaluation_mode: str = EvaluationMode.STANDARD_REFERENCE.value
    evaluation_protocol: Optional[str] = None
    evidence_category: Optional[str] = None
    requested_evaluation_mode: Optional[str] = None
    strict_split_failed: bool = False
    strict_split_error: Optional[str] = None
    evaluation_status: EvaluationStatus = EvaluationStatus.UNKNOWN
    acceptance_status: AcceptanceStatus = AcceptanceStatus.UNDETERMINED
    quality_accepted: Optional[bool] = None
    release_status: str = ReleaseStatus.NOT_EVALUATED.value
    eligible_for_release: bool = False

    # Legacy nullable scalar fields retained solely for backward compatibility.
    statistical_score: Optional[float] = None
    privacy_score: Optional[float] = None
    ml_utility_score: Optional[float] = None
    overall_score: Optional[float] = None
    passed: Optional[bool] = None

    failed_component: Optional[str] = None
    error_message: Optional[str] = None
    errors: List[Dict[str, Any]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    component_statuses: Dict[str, str] = Field(default_factory=dict)
    execution_metadata: Dict[str, Any] = Field(default_factory=dict)
    provenance: Dict[str, Any] = Field(default_factory=dict)
    acceptance_decision: Dict[str, Any] = Field(default_factory=dict)

    # Structured independent component envelopes (v2 contract).
    components: Dict[str, ComponentResult] = Field(default_factory=dict)

    # Component detail payloads (kept directly accessible for compatibility).
    schema_details: Dict[str, Any] = Field(default_factory=dict)
    data_quality_details: Dict[str, Any] = Field(default_factory=dict)
    statistical_details: Dict[str, Any] = Field(default_factory=dict)
    privacy_details: Dict[str, Any] = Field(default_factory=dict)
    ml_utility_details: Dict[str, Any] = Field(default_factory=dict)
    benchmark_evaluation_details: Dict[str, Any] = Field(default_factory=dict)
    robustness_details: Dict[str, Any] = Field(default_factory=dict)
    evidently_details: Dict[str, Any] = Field(default_factory=dict)

    # Dataset intelligence, preparation & prompt conflict tracking.
    dataset_intelligence: Dict[str, Any] = Field(default_factory=dict)
    preparation_manifest: Dict[str, Any] = Field(default_factory=dict)
    prompt_schema_conflicts: List[str] = Field(default_factory=list)

    # Optimization history and best-artifact selection metadata.
    iteration_history: List[Dict[str, Any]] = Field(default_factory=list)
    best_iteration: Optional[int] = None
